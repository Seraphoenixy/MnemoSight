"""
Request context for memory system operations.
"""

import copy
from dataclasses import dataclass, field, fields
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .cancellation import CancellationToken


@dataclass
class RequestContext:
    """
    Context for request authentication and authorization.

    This dataclass carries authentication data from HTTP requests to the
    memory engine operations. Beyond the Authorization header, a deployment can
    surface additional request headers to its extensions via ``extra_headers``
    (see HINDSIGHT_API_EXTENSION_PASSTHROUGH_HEADERS).
    """

    api_key: str | None = None
    api_key_id: str | None = None  # UUID of the API key used for authentication
    tenant_id: str | None = None  # Tenant identifier (set by extension after auth)
    internal: bool = False  # True for background/internal operations (skips extension auth)
    user_initiated: bool = False  # True for async operations that originated from a user request
    # True when this operation runs as a sub-step of a larger operation the caller is already
    # accounted for — e.g. a search a reflect issues against a linked bank on the caller's behalf.
    # Unlike ``internal`` it does NOT skip extension auth: the operation is still authorized as the
    # caller, because a validator must see who it acts for. It only marks the operation as not
    # independently chargeable, so a metering or quota extension can avoid counting it a second time
    # against the parent operation it belongs to.
    sub_operation: bool = False
    # Number of times this task has been retried. Populated by the worker
    # from async_operations.retry_count before dispatching to a task handler;
    # 0 for sync/HTTP requests and for the first worker attempt. Useful for
    # validators that want exponential backoff on repeated failures (e.g.
    # "defer for 2^retry_count minutes") without querying the DB themselves.
    retry_count: int = 0
    # Id of the async operation this task is executing. Populated by the worker
    # alongside retry_count; None for sync/HTTP requests. Lets a validator act
    # on the operation it is deciding about (e.g. cancel it rather than fail it)
    # without having to infer the row from the bank and its status. When retains
    # are folded into one execution this is the primary operation's id.
    operation_id: str | None = None
    # Cooperative cancellation signal for long-running operations. The HTTP
    # layer sets this to a token that fires when the client disconnects; the
    # engine checks it at stage boundaries and aborts abandoned work so it stops
    # consuming CPU/DB resources (issue #2122). None means "never cancelled" —
    # every checkpoint is a no-op.
    cancellation: "CancellationToken | None" = None
    # Request headers an operator opted into forwarding to extensions, keyed by
    # lower-cased header name. Populated by the HTTP and MCP transports from the
    # HINDSIGHT_API_EXTENSION_PASSTHROUGH_HEADERS allowlist; always empty unless
    # that variable is set, and it never carries a header absent from the
    # request. Lets a custom TenantExtension read an identity signal that isn't
    # the Authorization header — e.g. a per-caller assertion sent alongside a
    # shared bearer token by an authenticating proxy.
    extra_headers: dict[str, str] = field(default_factory=dict)
    # Tenant schema this context already authenticated into, memoised so one
    # request authenticates once. A request can reach the engine through more
    # than one entry point — the bank-alias resolution on the route class runs
    # before the endpoint's own engine call, and `precheck_for` before that — and
    # re-running the tenant extension for each would bill a deployment two or
    # three identity lookups per request for a single caller. Scoped to this
    # object, which the transports build per request; `internal` and
    authenticated_schema: str | None = None

    def derive(self, **changes: object) -> "RequestContext":
        """A copy of this context with ``changes`` applied to its fields.

        Use this rather than ``dataclasses.replace``, which builds a new instance from the declared
        fields only: anything a TenantExtension attached to the context while authenticating it (an
        access scope, for instance) would be missing from the copy, and a validator that reads it
        would see a caller it knows less about than the one who made the request. The copy shares
        the field values it does not change, exactly as ``replace`` does.
        """
        unknown = set(changes) - {f.name for f in fields(self)}
        if unknown:
            raise TypeError(f"RequestContext has no field(s): {', '.join(sorted(unknown))}")
        derived = copy.copy(self)
        for name, value in changes.items():
            setattr(derived, name, value)
        return derived

    def raise_if_cancelled(self) -> None:
        """Abort the current operation if its cancellation token has fired.

        A no-op when no token is attached, so engine code can call it at every
        stage boundary without caring whether the caller opted into cancellation.
        """
        if self.cancellation is not None:
            self.cancellation.raise_if_cancelled()
