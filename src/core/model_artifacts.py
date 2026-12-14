"""Pinned Gemma 4 E4B GGUF artifact catalog (Hugging Face LFS sizes and SHA-256).

Ref: Docs/implementation_plan.md, section 5, WP-02.
"""

from __future__ import annotations

from typing import Final

from pydantic import BaseModel, ConfigDict, Field

HF_REPO_ID: Final[str] = "unsloth/gemma-4-E4B-it-GGUF"
HF_COMMIT: Final[str] = "bfc15c382204943c3a8fff0c750b94ae2364d7a3"
DEFAULT_QUANT: Final[str] = "UD-Q8_K_XL"


class GGUFArtifact(BaseModel):
    """Pinned Hugging Face GGUF artifact metadata with LFS size and SHA-256."""

    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)

    quant: str
    filename: str
    size_bytes: int = Field(gt=0)
    sha256: str


_ARTIFACT_SPECS: Final[tuple[tuple[str, str, int, str], ...]] = (
    (
        "UD-Q8_K_XL",
        "gemma-4-E4B-it-UD-Q8_K_XL.gguf",
        8711507072,
        "21a5e0f214eb1055bc34602e62fe46254756ee3f3698abab6fe0607203359dff",
    ),
    (
        "UD-Q6_K_XL",
        "gemma-4-E4B-it-UD-Q6_K_XL.gguf",
        7457762432,
        "17b9c459b28b420ce20d75bcfc329db4fac1343792a964c3ae2e2680ce768932",
    ),
    (
        "UD-Q4_K_XL",
        "gemma-4-E4B-it-UD-Q4_K_XL.gguf",
        5126306944,
        "3cf61de12daa015ee0f7b68e7b7c541405bf220e1e942bad8b47cab827d7df80",
    ),
    (
        "Q4_K_M",
        "gemma-4-E4B-it-Q4_K_M.gguf",
        4977171584,
        "85a896a047553e842f25297ee5b031d64ff30147d9c4af17b1e4b394cd1fab87",
    ),
    (
        "UD-Q3_K_XL",
        "gemma-4-E4B-it-UD-Q3_K_XL.gguf",
        4588440704,
        "7558880ee42b79ab732481bd7250e85c41d9ef044b22634b8a912eb184224009",
    ),
)

KNOWN_GGUF_ARTIFACTS: Final[tuple[GGUFArtifact, ...]] = tuple(
    GGUFArtifact(quant=q, filename=f, size_bytes=s, sha256=h) for q, f, s, h in _ARTIFACT_SPECS
)
BY_QUANT: Final[dict[str, GGUFArtifact]] = {a.quant: a for a in KNOWN_GGUF_ARTIFACTS}
BY_FILENAME: Final[dict[str, GGUFArtifact]] = {a.filename: a for a in KNOWN_GGUF_ARTIFACTS}
SUPPORTED_QUANT_CHOICES: Final[tuple[str, ...]] = ("auto", *(a.quant for a in KNOWN_GGUF_ARTIFACTS))


def get_artifact_by_filename(filename: str) -> GGUFArtifact | None:
    """Look up a pinned GGUF artifact by exact filename, or return None if custom."""
    return BY_FILENAME.get(filename)


def build_hf_download_url(filename: str, repo_id: str = HF_REPO_ID, revision: str = HF_COMMIT) -> str:
    """Build the pinned Hugging Face resolve URL for a GGUF filename."""
    return f"https://huggingface.co/{repo_id}/resolve/{revision}/{filename}"
