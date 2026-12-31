"""Build the experimental real-model registry from trusted local artifact directories."""

from pathlib import Path

from . import nanodet_adapter as nano
from . import yolox_adapter as yolox
from .model_adapter import TrustedRegistry


def experimental_registry(nanodet_directory, yolox_directory, *, timing=None):
    """Paths are supplied by the host. User configuration selects only registered IDs."""
    return TrustedRegistry((
        nano.bind_nanodet(Path(nanodet_directory) / nano.ARTIFACT_NAME, timing=timing),
        yolox.bind_yolox(Path(yolox_directory) / yolox.ARTIFACT_NAME, timing=timing),
    ), default=nano.SPEC.identifier)
