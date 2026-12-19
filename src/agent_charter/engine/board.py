from agent_charter.engine.context import WorkspaceContext


def activity(base):
    return WorkspaceContext(base).journal_latest


def snapshot(base):
    ctx = base if isinstance(base, WorkspaceContext) else WorkspaceContext(base)
    return ctx.board.snapshot()


def render(base, entries=None):
    ctx = base if isinstance(base, WorkspaceContext) else WorkspaceContext(base)
    return ctx.board.render(entries)
