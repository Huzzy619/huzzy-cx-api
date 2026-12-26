"""How a conversation started, when that changes how it is treated later."""

DIRECT_CALL = "direct_call"


def is_direct_call(interaction) -> bool:
    """A person in the workspace placed this call themselves. No AI was on it."""

    return (interaction.metadata or {}).get("origin") == DIRECT_CALL
