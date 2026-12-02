from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any
from urllib.parse import parse_qsl

if TYPE_CHECKING:
    from pg0 import InstanceInfo, Pg0

logger = logging.getLogger(__name__)

DEFAULT_USERNAME = "hindsight"
DEFAULT_PASSWORD = "hindsight"
DEFAULT_DATABASE = "hindsight"


@dataclass(frozen=True)
class Pg0RunState:
    """Result of ensuring that an embedded PostgreSQL instance is running."""

    uri: str
    already_running: bool


class EmbeddedPostgres:
    """Manages an embedded PostgreSQL server instance using pg0-embedded."""

    def __init__(
        self,
        port: int | None = None,
        username: str = DEFAULT_USERNAME,
        password: str = DEFAULT_PASSWORD,
        database: str = DEFAULT_DATABASE,
        name: str = "hindsight",
        config: dict[str, str] | None = None,
        **kwargs,
    ):
        self.port = port  # None means pg0 will auto-assign
        self.username = username
        self.password = password
        self.database = database
        self.name = name
        # Extra postgresql.conf settings forwarded to Pg0 (e.g. ``max_connections``).
        # Useful when tests spawn many xdist workers that each open a pool against
        # the same pg0 instance — the postgres default of 100 max_connections is
        # easy to exhaust under that fan-out.
        self.config = config
        self._pg0: Pg0 | None = None
        self._cached_info: InstanceInfo | None = None
        self._owns_instance = False

    def _get_pg0(self) -> Pg0:
        if self._pg0 is None:
            try:
                from pg0 import Pg0
            except ImportError:
                raise ImportError(
                    "pg0-embedded is required for embedded PostgreSQL. "
                    "Install it with: pip install 'hindsight-api-slim[embedded-db]'"
                )
            # A kwargs BAG, assembled conditionally below. Inferred, its value type is the union
            # of everything in it, so the `**` unpack is checked as if every key could be every
            # type -- one diagnostic per parameter of the callee, none of them real.
            kwargs: dict[str, Any] = {
                "name": self.name,
                "username": self.username,
                "password": self.password,
                "database": self.database,
            }
            # Only set port if explicitly specified
            if self.port is not None:
                kwargs["port"] = self.port
            if self.config is not None:
                kwargs["config"] = self.config
            self._pg0 = Pg0(**kwargs)
        return self._pg0

    def _cached_run_state(self) -> Pg0RunState | None:
        info = self._cached_info
        if info is None or not info.running or not info.uri:
            return None
        return Pg0RunState(uri=info.uri, already_running=not self._owns_instance)

    def _invalidate_cache(self) -> None:
        self._cached_info = None
        self._owns_instance = False

    async def _probe(self) -> InstanceInfo:
        """Query pg0 once and cache the resulting instance state."""
        pg0 = self._get_pg0()
        loop = asyncio.get_running_loop()
        try:
            info = await loop.run_in_executor(None, pg0.info)
        except Exception:
            self._invalidate_cache()
            raise
        self._cached_info = info
        return info

    def _remember(self, info: InstanceInfo, *, owns_instance: bool | None = None) -> None:
        self._cached_info = info
        if owns_instance is not None:
            self._owns_instance = owns_instance

    async def _start(
        self,
        *,
        max_retries: int,
        retry_delay: float,
        initial_info: InstanceInfo | None,
        probe_if_missing: bool,
    ) -> Pg0RunState:
        """Start once and return the ownership and URI observed by that operation."""
        port_info = f"port={self.port}" if self.port else "port=auto"
        logger.info(f"Starting embedded PostgreSQL (name={self.name}, {port_info})...")

        pg0 = self._get_pg0()
        loop = asyncio.get_running_loop()
        if initial_info is None and probe_if_missing:
            try:
                initial_info = await self._probe()
            except Exception:
                logger.debug("Could not check whether pg0 instance %s exists", self.name, exc_info=True)

        # The pre-start data directory is the only signal that distinguishes a
        # newly created, empty instance from an existing stopped one.
        is_new = initial_info is not None and getattr(initial_info, "data_dir", object()) is None
        last_error = None

        for attempt in range(1, max_retries + 1):
            try:
                info = await loop.run_in_executor(None, pg0.start)
                uri = info.uri
                if not uri:
                    raise RuntimeError("pg0 reported a start but returned no connection URI")
                self._remember(info, owns_instance=True)
                logger.info(f"PostgreSQL started: {uri}")
                if is_new:
                    logger.warning(
                        f"Created a NEW, EMPTY embedded PostgreSQL instance '{self.name}'. If you meant to use "
                        "an existing database, set HINDSIGHT_API_DATABASE_URL (or "
                        "HINDSIGHT_EMBED_API_DATABASE_URL for hindsight-embed) and restart."
                    )
                return Pg0RunState(uri=uri, already_running=False)
            except Exception as e:
                self._invalidate_cache()
                last_error = str(e)
                # The API and the worker of one deployment share an instance, and each starts it:
                # the second one used to fail all five attempts on "Instance already running" and exit.
                # Running means started: use it. A failing status check falls through to the normal retry.
                if "already running" in last_error.lower():
                    try:
                        running = await self._probe()
                    except Exception:
                        logger.debug("Could not check pg0 instance %s status", self.name, exc_info=True)
                        running = None
                    if running is not None and running.running and running.uri:
                        self._remember(running, owns_instance=False)
                        logger.info(f"PostgreSQL already running: {running.uri}")
                        return Pg0RunState(uri=running.uri, already_running=True)
                if attempt < max_retries:
                    delay = retry_delay * (2 ** (attempt - 1))
                    logger.debug(f"pg0 start attempt {attempt}/{max_retries} failed: {last_error}")
                    logger.debug(f"Retrying in {delay:.1f}s...")
                    await asyncio.sleep(delay)
                else:
                    logger.debug(f"pg0 start attempt {attempt}/{max_retries} failed: {last_error}")

        raise RuntimeError(
            f"Failed to start embedded PostgreSQL after {max_retries} attempts. Last error: {last_error}"
        )

    async def start(self, max_retries: int = 5, retry_delay: float = 4.0) -> str:
        """Start the PostgreSQL server with retry logic."""
        state = await self._start(
            max_retries=max_retries,
            retry_delay=retry_delay,
            initial_info=None,
            probe_if_missing=True,
        )
        return state.uri

    async def stop(self) -> None:
        """Stop the PostgreSQL server."""
        loop = asyncio.get_running_loop()
        await loop.run_in_executor(None, self.stop_sync)

    def stop_sync(self) -> None:
        """Stop without an executor, including during interpreter shutdown.

        Python shuts down its thread pools before ordinary atexit callbacks.
        Exit cleanup must therefore call pg0 directly instead of creating a new
        event loop whose executor can no longer accept work.
        """
        self._invalidate_cache()
        pg0 = self._get_pg0()
        logger.info(f"Stopping embedded PostgreSQL (name: {self.name})...")

        try:
            pg0.stop()
            logger.info("Embedded PostgreSQL stopped")
        except Exception as e:
            if "not running" in str(e).lower():
                return
            raise RuntimeError(f"Failed to stop PostgreSQL: {e}")

    async def get_uri(self) -> str:
        """Get the connection URI for the PostgreSQL server."""
        cached = self._cached_run_state()
        if cached is not None:
            return cached.uri
        if self._cached_info is not None and not self._cached_info.running:
            raise RuntimeError(f"pg0 instance '{self.name}' is not running")
        info = await self._probe()
        if not info.uri:
            raise RuntimeError(f"pg0 instance '{self.name}' is not running")
        self._remember(info, owns_instance=False)
        return info.uri

    async def is_running(self) -> bool:
        """Check if the PostgreSQL server is currently running."""
        if self._cached_run_state() is not None:
            return True
        if self._cached_info is not None:
            return bool(self._cached_info.running)
        try:
            info = await self._probe()
            return info is not None and info.running
        except Exception:
            return False

    async def ensure_running_state(
        self,
        max_retries: int = 5,
        retry_delay: float = 4.0,
    ) -> Pg0RunState:
        """Ensure once and return whether this call observed an instance already running."""
        cached = self._cached_run_state()
        if cached is not None:
            return cached

        info = self._cached_info
        if info is None:
            try:
                info = await self._probe()
            except Exception:
                logger.debug("Could not probe pg0 instance %s before startup", self.name, exc_info=True)

        if info is not None and info.running and info.uri:
            self._remember(info, owns_instance=False)
            return Pg0RunState(uri=info.uri, already_running=True)

        return await self._start(
            max_retries=max_retries,
            retry_delay=retry_delay,
            initial_info=info,
            probe_if_missing=False,
        )

    async def ensure_running(self) -> str:
        """Ensure the PostgreSQL server is running, starting it if needed."""
        state = await self.ensure_running_state()
        return state.uri


@dataclass(frozen=True)
class Pg0Url:
    """Parsed representation of a ``pg0`` embedded-database URL.

    ``username``/``password`` are ``None`` when the URL omits credentials, in
    which case the pg0 defaults (``hindsight``/``hindsight``) apply.
    """

    is_pg0: bool
    instance_name: str | None = None
    port: int | None = None
    username: str | None = None
    password: str | None = None
    # postgresql.conf settings from the query string, e.g. ?max_connections=300
    config: dict[str, str] | None = None


def parse_pg0_url(db_url: str) -> Pg0Url:
    """
    Parse a database URL and check if it's a pg0:// embedded database URL.

    Supports:
    - "pg0" -> default instance "hindsight"
    - "pg0://instance-name" -> named instance
    - "pg0://instance-name:port" -> named instance with explicit port
    - "pg0://user:pwd@instance-name:port" -> named instance with credentials
      (``user`` or ``user:pwd``; either half may be present)
    - "...?max_connections=300&shared_buffers=256MB" -> postgresql.conf settings
      for any of the forms above
    - Any other URL (e.g., postgresql://) -> not a pg0 URL

    Args:
        db_url: The database URL to parse

    Returns:
        A :class:`Pg0Url`. When ``is_pg0`` is False the remaining fields are None.
    """
    if db_url == "pg0" or db_url.startswith("pg0?"):
        config = dict(parse_qsl(db_url[4:])) or None
        return Pg0Url(is_pg0=True, instance_name="hindsight", config=config)

    if not db_url.startswith("pg0://"):
        return Pg0Url(is_pg0=False)

    url_part = db_url[6:]  # Remove "pg0://"

    # Split optional "user:pwd@" credentials from the "instance:port" host part.
    # rsplit on the last "@" so passwords may contain "@".
    username: str | None = None
    password: str | None = None
    if "@" in url_part:
        creds, url_part = url_part.rsplit("@", 1)
        user_part, sep, pwd_part = creds.partition(":")
        username = user_part or None
        password = pwd_part if sep else None

    # Query string after the host so a "?" inside the password is left alone.
    url_part, _, query = url_part.partition("?")
    config = dict(parse_qsl(query)) or None

    if ":" in url_part:
        instance_name, port_str = url_part.rsplit(":", 1)
        port: int | None = int(port_str)
    else:
        instance_name, port = url_part, None

    return Pg0Url(
        is_pg0=True,
        instance_name=instance_name or "hindsight",
        port=port,
        username=username,
        password=password,
        config=config,
    )


async def resolve_database_url(db_url: str) -> str:
    """
    Resolve a database URL, handling pg0:// embedded database URLs.

    If the URL is a pg0:// URL, starts the embedded PostgreSQL and returns
    the actual postgresql:// connection URL. Otherwise, returns the URL unchanged.

    Args:
        db_url: Database URL (pg0://, pg0, or postgresql://)

    Returns:
        The resolved postgresql:// connection URL
    """
    parsed = parse_pg0_url(db_url)
    if parsed.is_pg0:
        # A kwargs BAG, assembled conditionally below. Inferred, its value type is the union of
        # everything in it, so the `**` unpack is checked as if every key could be every type --
        # one diagnostic per parameter of the callee, none of them real.
        kwargs: dict[str, Any] = {"name": parsed.instance_name, "port": parsed.port, "config": parsed.config}
        if parsed.username is not None:
            kwargs["username"] = parsed.username
        if parsed.password is not None:
            kwargs["password"] = parsed.password
        pg0 = EmbeddedPostgres(**kwargs)
        return await pg0.ensure_running()
    return db_url
