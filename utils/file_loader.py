"""
utils/file_loader.py
Utility for reading requirement documents (txt, md, pdf).
PDF extraction will use pdfplumber (added in requirements.txt).
"""

from __future__ import annotations
from pathlib import Path


def load_requirement(file_path: str) -> str:
    """
    Load requirement text from .txt, .md, or .pdf files.

    Parameters
    ----------
    file_path : str
        Path to the requirement document.

    Returns
    -------
    str
        Extracted plain text content.
    """
    path = Path(file_path)
    if not path.exists():
        raise FileNotFoundError(f"Requirement file not found: {file_path}")

    suffix = path.suffix.lower()

    if suffix in {".txt", ".md"}:
        return path.read_text(encoding="utf-8")

    if suffix == ".pdf":
        try:
            import pdfplumber
        except ImportError as exc:
            raise ImportError(
                "pdfplumber is required for PDF support. "
                "Install it with: pip install pdfplumber"
            ) from exc
        with pdfplumber.open(path) as pdf:
            return "\n".join(
                page.extract_text() or "" for page in pdf.pages
            )

    raise ValueError(f"Unsupported file type: {suffix}. Use .txt, .md, or .pdf")
