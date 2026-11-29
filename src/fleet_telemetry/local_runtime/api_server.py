from __future__ import annotations

import argparse
import json
import logging
import re
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from fleet_telemetry.config import configure_logging
from fleet_telemetry.lambdas import ingest_api
from fleet_telemetry.local_runtime import LocalLambdaContext

logger = logging.getLogger(__name__)

ROUTES: list[tuple[str, re.Pattern[str]]] = [
    ("GET", re.compile(r"^/v1/health$")),
    ("POST", re.compile(r"^/v1/telemetry$")),
    ("POST", re.compile(r"^/v1/telemetry/batch$")),
    ("GET", re.compile(r"^/v1/vehicles/(?P<vehicle_id>[^/]+)/twin$")),
    ("GET", re.compile(r"^/v1/fleets/(?P<operator_id>[^/]+)/vehicles$")),
]

MAX_BODY_BYTES = 6 * 1024 * 1024


def build_apigw_v2_event(method: str, raw_path: str, body: str | None) -> dict[str, Any] | None:
    """Return an API Gateway v2.0 proxy event, or None when no route matches."""
    path = raw_path.split("?", 1)[0]
    for route_method, pattern in ROUTES:
        match = pattern.match(path)
        if match and route_method == method:
            return {
                "version": "2.0",
                "routeKey": f"{route_method} {pattern.pattern}",
                "rawPath": path,
                "requestContext": {"http": {"method": method, "path": path}, "requestId": uuid.uuid4().hex},
                "pathParameters": match.groupdict() or None,
                "body": body,
                "isBase64Encoded": False,
            }
    return None


def invoke(method: str, raw_path: str, body: str | None) -> tuple[int, dict[str, str], str]:
    """Route an HTTP request to the ingest API Lambda, as API Gateway would.

    Args:
        method: HTTP method.
        raw_path: Request path, including any query string.
        body: Request body, or ``None``.

    Returns:
        Status code, response headers and response body; 404 if no route matches.
    """
    event = build_apigw_v2_event(method, raw_path, body)
    if event is None:
        return 404, {"Content-Type": "application/json"}, json.dumps({"message": "Not Found"})
    ctx = LocalLambdaContext(function_name="fleet-local-ingest-api", aws_request_id=event["requestContext"]["requestId"])
    resp = ingest_api.lambda_handler(event, ctx)
    return int(resp["statusCode"]), dict(resp.get("headers") or {}), str(resp.get("body", ""))


class _Handler(BaseHTTPRequestHandler):
    server_version = "fleet-local-apigw/1.0"

    def _dispatch(self, method: str) -> None:
        """Read the request, invoke the Lambda and write its response.

        Bodies over ``MAX_BODY_BYTES`` get 413; a Lambda exception gets 502.

        Args:
            method: HTTP method of the request.
        """
        length = int(self.headers.get("Content-Length") or 0)
        if length > MAX_BODY_BYTES:
            self._send(413, {"Content-Type": "application/json"}, json.dumps({"message": "Payload too large"}))
            return
        body = self.rfile.read(length).decode("utf-8") if length else None
        try:
            status, headers, payload = invoke(method, self.path, body)
        except Exception:
            logger.exception("Lambda invocation failed")
            status, headers, payload = 502, {"Content-Type": "application/json"}, json.dumps({"message": "Internal Server Error"})
        self._send(status, headers, payload)

    def _send(self, status: int, headers: dict[str, str], payload: str) -> None:
        """Write an HTTP response with a ``Content-Length`` header.

        Args:
            status: HTTP status code.
            headers: Response headers.
            payload: Response body.
        """
        data = payload.encode("utf-8")
        self.send_response(status)
        for key, value in headers.items():
            self.send_header(key, value)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:
        """Handle a GET request."""
        self._dispatch("GET")

    def do_POST(self) -> None:
        """Handle a POST request."""
        self._dispatch("POST")

    def log_message(self, format: str, *args: Any) -> None:
        """Send the server's access log to the application logger instead of stderr.

        Args:
            format: printf-style format string.
            *args: Values for the format string.
        """
        logger.info("%s - %s", self.address_string(), format % args)


def main(argv: list[str] | None = None) -> int:
    """Run the local API Gateway emulator until interrupted (``fleet-local-api``).

    Args:
        argv: Command-line arguments; ``None`` reads ``sys.argv``.

    Returns:
        Process exit code.
    """
    configure_logging()
    parser = argparse.ArgumentParser(prog="fleet-local-api", description="Local API Gateway v2 emulator.")
    parser.add_argument("--host", default="127.0.0.1", help="Use 0.0.0.0 inside containers.")
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args(argv)

    server = ThreadingHTTPServer((args.host, args.port), _Handler)
    logger.info("Local API Gateway listening on http://%s:%d", args.host, args.port)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
