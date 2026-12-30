"""How the rest of the platform recognises a home page demo call."""

DEMO_CALL_PREFIX = "demo-"


def is_demo_call(interaction) -> bool:
    return interaction.is_simulation and interaction.provider_call_id.startswith(
        DEMO_CALL_PREFIX
    )
