"""Small HTTPS transport for approved integrations. Redirects and proxies are absent."""
from decimal import Decimal
from http.client import HTTPSConnection, HTTPException
import json
import ssl


class UpstreamError(RuntimeError):
    def __init__(self, message, status=None):
        super().__init__(message)
        self.status = status


def request_json(host, method, path, headers, body=None, *, timeout=8):
    if host not in {"generativelanguage.googleapis.com", "sandbox.cashfree.com"}:
        raise ValueError("Outbound host is outside the integration allowlist")
    if not path.startswith("/") or path.startswith("//") or len(path) > 500:
        raise ValueError("Invalid integration request path")
    connection = HTTPSConnection(host, 443, timeout=timeout, context=ssl.create_default_context())
    try:
        connection.request(method, path, body=body, headers=headers)
        response = connection.getresponse()
        if not 200 <= response.status < 300:
            raise UpstreamError("Provider returned an unsuccessful HTTP status", response.status)
        raw = response.read(262145)
        if len(raw) > 262144:
            raise UpstreamError("Provider response exceeded its size limit")
        data = json.loads(raw, parse_float=Decimal, parse_constant=_invalid_number)
        if not isinstance(data, dict):
            raise UpstreamError("Provider did not return an object")
        return data
    except (OSError, HTTPException, ValueError) as error:
        raise UpstreamError("Provider was unreachable or returned an invalid response") from error
    finally:
        connection.close()


def _invalid_number(value):
    raise ValueError("Invalid provider number")
