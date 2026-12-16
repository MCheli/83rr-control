"""Errors that carry a caller-facing message separately from internal detail.

`public` is written for the signed-in caller and is the only text an HTTP response
may carry. `detail` (exception text, TLS errors, Kubernetes client output) goes to
str(exc), so it still reaches the service log and the audit row, never the
response body. Handlers return `exc.public`, not str(exc).
"""


class PublicError(Exception):
    def __init__(self, public: str, status: int | None = None, detail: str = ""):
        super().__init__(f"{public} ({detail})" if detail else public)
        self.public = public
        self.status = status
