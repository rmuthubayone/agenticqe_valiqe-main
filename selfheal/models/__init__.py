"""
Models: the providers a heal may ask when code alone cannot pick the
element - each one file behind one interface (base.Provider), so another
(GPT, Gemini, ...) is one more file and one name in PROVIDERS.

    claude_cli.py   the Claude Code CLI (the user's plan; no API key)      default ON
    ollama.py       a local model through Ollama (qwen2.5-coder:3b)        default OFF
    claude_mcp.py   Claude through selfheal's MCP tools (mcp_tools.py):    default ON
                    the last layer - it searches the page and checks
                    what it proposes on the live page
    anthropic_api.py  Claude through the Claude API (the anthropic SDK; an    default OFF
                    API key, or Bedrock / Vertex / Foundry): "anthropic",
                    one prompt, and "anthropic_tools", the tools without
                    the CLI - for CI and anywhere nobody is signed in
    scripted.py     answers given in the config (tests only)

Usage:
    from selfheal.models import provider
    answer, usage = provider("claude", config).ask(prompt, schema)
    result = provider("claude_mcp", config).solve(case, check)
"""

from selfheal.models.base import ModelError, Provider


def provider(name, config):
    """The provider of that name, set up from config["providers"][name]."""

    settings = (config.get("providers") or {}).get(name) or {}
    if name == "claude":
        from selfheal.models.claude_cli import ClaudeCli
        return ClaudeCli(settings)
    if name == "claude_mcp":
        from selfheal.models.claude_mcp import ClaudeMcp
        return ClaudeMcp(settings)
    if name == "anthropic":
        from selfheal.models.anthropic_api import AnthropicApi
        return AnthropicApi(settings)
    if name == "anthropic_tools":
        from selfheal.models.anthropic_api import AnthropicTools
        return AnthropicTools(settings)
    if name == "ollama":
        from selfheal.models.ollama import Ollama
        return Ollama(settings)
    if name == "scripted":
        from selfheal.models.scripted import Scripted
        return Scripted(settings)
    raise ModelError(f"no provider named {name!r}")


__all__ = ["ModelError", "Provider", "provider"]
