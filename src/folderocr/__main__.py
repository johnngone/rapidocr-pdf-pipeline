import argparse
import os


def main():
    parser = argparse.ArgumentParser(
        description="Local PDF Folder OCR dashboard and watched-folder service"
    )
    parser.add_argument(
        "--root", help="Local development root containing the four folders"
    )
    parser.add_argument("--models", help="Directory of pinned ONNX models")
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=8080)
    args = parser.parse_args()
    if args.root:
        os.environ["FOLDER_OCR_ROOT"] = args.root
    if args.models:
        os.environ["FOLDER_OCR_MODELS"] = args.models
    from .config import Paths
    import tempfile

    paths = Paths()
    paths.initialize()
    tempfile.tempdir = str(paths.data / "uploads")
    from .web import create_app
    import uvicorn

    uvicorn.run(create_app(), host=args.host, port=args.port, workers=1)


if __name__ == "__main__":
    main()
