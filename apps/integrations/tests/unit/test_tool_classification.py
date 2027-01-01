"""How discovered OpenAPI operations are classified."""

from apps.integrations.services.sources.discovery import discover_openapi


def _discover(path, method, operation=None, **extra):
    operation = {"operationId": "op", **(operation or {}), **extra}
    (tool,) = discover_openapi({"paths": {path: {method: operation}}})
    return tool


def _param(name, where="query"):
    return {"name": name, "in": where, "schema": {"type": "string"}}


def test_reads_are_read_tier_whatever_their_name():
    assert _discover("/refunds/{id}", "get").action_tier == "read"


def test_money_movement_and_deletes_are_high_risk():
    assert _discover("/v1/refunds", "post").action_tier == "high_risk"
    assert _discover("/x", "post", operationId="initiateTransfer").action_tier == (
        "high_risk"
    )
    assert _discover("/cards/{id}", "delete").action_tier == "high_risk"


def test_words_inside_other_words_do_not_count():
    # "prepayment-preview" is not "payment"; "transferable" is not "transfer".
    assert _discover("/quotes/prepaymentpreview", "post").action_tier == "write"
    assert _discover("/x", "post", operationId="markTransferable").action_tier == (
        "write"
    )


def test_identity_comes_from_what_the_caller_supplies():
    lookup = _discover(
        "/accounts/{account_number}",
        "get",
        parameters=[_param("account_number", "path")],
    )

    assert lookup.requires_idv is True

    # A status endpoint that merely returns an account_id is public.
    status = _discover(
        "/status",
        "get",
        responses={
            "200": {
                "content": {
                    "application/json": {
                        "schema": {"properties": {"account_id": {"type": "string"}}}
                    }
                }
            }
        },
    )

    assert status.requires_idv is False


def test_vendor_extensions_override_the_guess():
    tool = _discover(
        "/v1/refunds",
        "post",
        **{"x-kora-action-tier": "write", "x-kora-requires-idv": True},
    )

    assert tool.action_tier == "write"
    assert tool.requires_idv is True

    public = _discover(
        "/accounts/{id}/branch",
        "get",
        parameters=[_param("id", "path")],
        **{"x-kora-requires-idv": False},
    )

    assert public.requires_idv is False
