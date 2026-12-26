from mcp.server.mcpserver.exceptions import ToolError


class KBError(ToolError, ValueError):
    """Any knowledge-base misuse; the message teaches the calling model the correct next step.

    A `ToolError` because from mcp 2.x the SDK sends a caller the text of that type only:
    anything else arrives as a bare "Error executing tool kb_x", which teaches nothing."""


class GitError(KBError):
    """A git operation failed; the checkout is always left clean (never mid-rebase)."""


class FrontmatterError(KBError):
    """The concept's YAML frontmatter is missing or invalid."""
