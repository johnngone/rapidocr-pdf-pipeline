import ctypes

import pytest

from folderocr.engine import cuda_convolution_algorithm


@pytest.mark.parametrize(
    "major,expected", [(6, "DEFAULT"), (7, "HEURISTIC"), (8, "HEURISTIC")]
)
def test_convolution_selection_queries_configured_cuda_device(
    monkeypatch, major, expected
):
    class Driver:
        def cuInit(self, flags):
            return 0

        def cuDeviceGet(self, output, device):
            assert device == 2
            output._obj.value = device
            return 0

        def cuDeviceComputeCapability(self, out_major, out_minor, device):
            assert device.value == 2
            out_major._obj.value = major
            out_minor._obj.value = 1
            return 0

    monkeypatch.setattr(ctypes, "CDLL", lambda name: Driver())
    assert cuda_convolution_algorithm(2) == expected


def test_convolution_selection_keeps_previous_behavior_if_driver_unavailable(
    monkeypatch,
):
    def unavailable(name):
        raise OSError("No driver")

    monkeypatch.setattr(ctypes, "CDLL", unavailable)
    assert cuda_convolution_algorithm(0) == "HEURISTIC"


def test_convolution_selection_handles_cuda_initialization_error(monkeypatch):
    class Driver:
        def cuInit(self, flags):
            return 1

    monkeypatch.setattr(ctypes, "CDLL", lambda name: Driver())
    assert cuda_convolution_algorithm(0) == "HEURISTIC"
