from contextlib import closing

import pikepdf
import pymupdf as fitz
import pypdfium2 as pdfium
import pytest

from folderocr.pdf import add_text, image_hashes, save_searchable_pdf


@pytest.mark.parametrize("compressed_image", [False, True])
def test_dense_ocr_compact_save_preserves_content(tmp_path, compressed_image):
    legacy, compact = tmp_path / "legacy.pdf", tmp_path / "compact.pdf"
    with fitz.open() as doc:
        page = doc.new_page(width=400, height=600)
        image = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 16, 16), False)
        image.clear_with(135)
        xref = page.insert_image(fitz.Rect(10, 10, 60, 60), pixmap=image)
        doc.update_stream(xref, image.samples, compress=compressed_image)
        assert (doc.xref_get_key(xref, "Filter")[0] != "null") == compressed_image
        page.insert_text((100, 30), "VISIBLE NATIVE TEXT")
        page.draw_rect((90, 40, 300, 70), color=(1, 0, 0))
        add_text(
            page,
            [
                {
                    "text": f"BRAKE VALVE {n:03}",
                    "quad": [[20, y], [250, y], [250, y + 2], [20, y + 2]],
                }
                for n in range(200)
                for y in [80 + n * 2.4]
            ]
            + [
                {
                    "text": "RAIL \u8eca",
                    "quad": [[300, 80], [320, 80], [320, 100], [300, 100]],
                }
            ],
        )
        doc.new_page(width=400, height=600)  # Empty pages have no content stream.
        doc.subset_fonts()
        doc.save(legacy, garbage=4, deflate=False)
        save_searchable_pdf(doc, compact)

    assert compact.stat().st_size < legacy.stat().st_size * 0.7
    with fitz.open(legacy) as before, fitz.open(compact) as after:
        assert image_hashes(before) == image_hashes(after)
        for source, output in zip(before, after, strict=True):
            assert source.get_text() == output.get_text()
            assert source.get_texttrace() == output.get_texttrace()
            assert source.get_pixmap().samples == output.get_pixmap().samples
            assert source.get_drawings() == output.get_drawings()
            assert len(output.get_contents()) <= 1
        assert after[0].search_for("BRAKE VALVE 199")
        assert (
            after.xref_get_key(after[0].get_contents()[0], "Filter")[1]
            == "/FlateDecode"
        )
    with pikepdf.open(compact) as pdf:
        assert not pdf.check_pdf_syntax()
    with pdfium.PdfDocument(legacy) as before, pdfium.PdfDocument(compact) as after:
        for index in range(len(before)):
            with closing(before[index]) as source, closing(after[index]) as output:
                with (
                    closing(source.get_textpage()) as source_text,
                    closing(output.get_textpage()) as output_text,
                ):
                    assert source_text.get_text_range() == output_text.get_text_range()
                assert (
                    source.render().to_pil().tobytes()
                    == output.render().to_pil().tobytes()
                )
