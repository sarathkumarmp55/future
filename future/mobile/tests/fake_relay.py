"""A stand-in for future.mobile.push.relay.RelayClient (Plan 5 Tasks 7-8).

    with FakeRelay() as relay:   # patches future.mobile.push.relay.get_relay
        ...
    relay.seal(t) == "sealed:" + t; relay.sends records each send call; relay.statuses scripts
    send's results (default "ok" for every token); relay.error (a message or a RelayError) makes
    every call raise; relay.send_errors (RelayErrors) are raised by the next sends, one each, before
    they succeed. Entering and leaving also reset the relay breaker and Error Log windows
    (future.mobile.push.relay.reset_relay_guards), so no test inherits another's.

Code under test must call `future.mobile.push.relay.get_relay()` through the module (not a name imported
from it), so this one patch covers it.
"""

from unittest.mock import patch

from future.mobile.push.relay import RelayError, reset_relay_guards


class FakeRelay:
	def __init__(
		self,
		statuses: list[str] | None = None,
		error: str | RelayError | None = None,
		send_errors: list[RelayError] | None = None,
	):
		self.site_id = "site-a"
		self.statuses = statuses
		self.error = error
		self.send_errors = list(send_errors or [])
		self.seals: list[str] = []
		self.sends: list[dict] = []
		self.attempts = 0
		self.seal_attempts = 0
		self._patch = patch("future.mobile.push.relay.get_relay", return_value=self)

	def __enter__(self) -> "FakeRelay":
		reset_relay_guards()
		self._patch.start()
		return self

	def __exit__(self, *exc) -> None:
		self._patch.stop()
		reset_relay_guards()

	def _raise(self) -> None:
		if self.error:
			raise self.error if isinstance(self.error, RelayError) else RelayError(self.error)

	def seal(self, token: str) -> str:
		self.seal_attempts += 1
		self._raise()
		self.seals.append(token)
		return "sealed:" + token

	def send(self, tokens, title, body, data, collapse_key) -> list[str]:
		self.attempts += 1
		self._raise()
		if self.send_errors:
			raise self.send_errors.pop(0)
		self.sends.append(
			{
				"tokens": list(tokens),
				"title": title,
				"body": body,
				"data": dict(data),
				"collapse_key": collapse_key,
			}
		)
		statuses = self.statuses if self.statuses is not None else ["ok"] * len(tokens)
		return list(statuses[: len(tokens)])
