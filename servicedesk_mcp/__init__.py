"""MCP-сервер ServiceDesk: инструкции (PDF/txt) и создание заявок в поддержку."""
__all__ = ["build_server", "main"]


def __getattr__(name):
    # Ленивый импорт: `import servicedesk_mcp` не должен тянуть за собой pypdf, PIL и
    # pdf2image — тестам подмодулей они не нужны.
    if name in __all__:
        from . import server
        return getattr(server, name)
    raise AttributeError(name)
