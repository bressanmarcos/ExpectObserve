"""Metadata hook: the repository README is the package readme.

README.md lives only at the repository root, outside this folder,
where hatchling will not read a static ``readme``. The sdist copies
it in, so a build from the sdist reads that copy. Both packages carry
this same file; tests/test_packaging.py keeps them identical.
"""

from pathlib import Path

from hatchling.metadata.plugin.interface import MetadataHookInterface


class ReadmeHook(MetadataHookInterface):
    """Set ``readme`` from the sdist copy or the repository root."""

    def update(self, metadata: dict) -> None:
        """Read the first README.md found."""
        root = Path(self.root)
        readme = next(
            path
            for path in (root / "README.md", root.parent.parent / "README.md")
            if path.is_file()
        )
        metadata["readme"] = {
            "content-type": "text/markdown",
            "text": readme.read_text(encoding="utf-8"),
        }
