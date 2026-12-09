from __future__ import annotations

import argparse
import json
import os
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Sequence
from urllib.parse import parse_qs, urlparse

from .brass_exp_registry import VersionConflictError
from .piston_ab_ledger import LedgerTamperError
from .pipeline import BrassLappingABPipeline


ROUTE_CATALOG: tuple[dict[str, str], ...] = (
    {"method": "GET", "path": "/healthz", "summary": "Service liveness and vault status"},
    {"method": "GET", "path": "/routes", "summary": "Registered HTTP API route catalog"},
    {"method": "GET", "path": "/api/v1/brass/policy", "summary": "Active experiment snapshots and config hashes"},
    {"method": "GET", "path": "/api/v1/brass/leak/sheet", "summary": "Fetch an issued reviewable leak inspection sheet by batch_key/batch_id"},
    {"method": "POST", "path": "/api/v1/brass/assign", "summary": "Orthogonal A/B dispatch and OOD probe"},
    {"method": "POST", "path": "/api/v1/brass/airseal/monitor", "summary": "SRM chi-square and Welford leakage check with robust leak sheet"},
    {"method": "POST", "path": "/api/v1/brass/breaker/evaluate", "summary": "30-day rework breaker, robust leak sheet and auto-trip rollback"},
    {"method": "POST", "path": "/api/v1/brass/eval/uplift", "summary": "Shifted LogSumExp and CUPED uplift report"},
    {"method": "POST", "path": "/api/v1/brass/policy/publish", "summary": "Optimistic-lock experiment publish"},
    {"method": "POST", "path": "/api/v1/brass/policy/rollback", "summary": "Optimistic-lock experiment rollback"},
    {"method": "POST", "path": "/api/v1/brass/ledger/export", "summary": "Verify SHA-256 chain and export JSON"},
)


def make_handler_class(pipeline: BrassLappingABPipeline) -> type[BaseHTTPRequestHandler]:
    class BrassHornHandler(BaseHTTPRequestHandler):
        server_version = "BrassHornAB/0.1"

        def log_message(self, format: str, *args: object) -> None:
            return

        def _send_json(self, status: int, payload: dict[str, Any]) -> None:
            raw = (json.dumps(payload, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _read_json_body(self) -> dict[str, Any]:
            length_hdr = self.headers.get("Content-Length", "0")
            try:
                length = int(length_hdr)
            except ValueError as exc:
                raise ValueError("Invalid Content-Length header") from exc
            if length <= 0:
                return {}
            raw = self.rfile.read(length)
            parsed = json.loads(raw.decode("utf-8"))
            if not isinstance(parsed, dict):
                raise ValueError("JSON request body must be an object")
            return parsed

        def do_GET(self) -> None:
            parsed_url = urlparse(self.path)
            path = parsed_url.path
            if path == "/healthz":
                status = pipeline.status_snapshot()
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "status": "ok",
                        "service": "brass-horn-ab",
                        "vault_status": status["vault_status"],
                        "active_experiments": len(status["active_experiments"]),
                    },
                )
                return
            if path == "/routes":
                self._send_json(HTTPStatus.OK, {"routes": list(ROUTE_CATALOG)})
                return
            if path == "/api/v1/brass/leak/sheet":
                query = parse_qs(parsed_url.query)
                batch_key = (query.get("batch_key") or query.get("batch_id") or [""])[0]
                if not batch_key:
                    self._send_json(
                        HTTPStatus.BAD_REQUEST,
                        {"error": "BAD_REQUEST", "detail": "batch_key or batch_id query parameter required"},
                    )
                    return
                sheet = pipeline.get_issued_leak_sheet(batch_key)
                if sheet is None:
                    self._send_json(
                        HTTPStatus.NOT_FOUND,
                        {"error": "LEAK_SHEET_NOT_FOUND", "batch_key": batch_key},
                    )
                    return
                self._send_json(HTTPStatus.OK, sheet)
                return
            if path == "/api/v1/brass/policy":
                self._send_json(HTTPStatus.OK, pipeline.status_snapshot())
                return
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "NOT_FOUND", "path": path})

        def do_POST(self) -> None:
            path = self.path.split("?", 1)[0]
            try:
                body = self._read_json_body()
            except (ValueError, json.JSONDecodeError) as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "INVALID_JSON", "detail": str(exc)})
                return

            try:
                if path == "/api/v1/brass/assign":
                    result = pipeline.assign_technician(body)
                    self._send_json(HTTPStatus.OK, result)
                    return

                if path == "/api/v1/brass/airseal/monitor":
                    result = pipeline.evaluate_airseal_and_breaker(
                        exp_id=str(body["exp_id"]),
                        observations_raw=body.get("airseal_observations", []),
                        expected_weights=body.get("expected_weights", {}),
                        reference_utc=str(body["reference_utc"]),
                        srm_counts_override=body.get("srm_counts"),
                        auto_trip=False,
                        batch_id=(
                            body.get("batch_id")
                            or body.get("submission_id")
                            or body.get("idempotency_key")
                        ),
                        default_station_id=body.get("station_id") or body.get("station"),
                    )
                    self._send_json(HTTPStatus.OK, result)
                    return

                if path == "/api/v1/brass/breaker/evaluate":
                    result = pipeline.evaluate_airseal_and_breaker(
                        exp_id=str(body["exp_id"]),
                        observations_raw=body.get("airseal_observations", []),
                        expected_weights=body.get("expected_weights", {}),
                        reference_utc=str(body["reference_utc"]),
                        srm_counts_override=body.get("srm_counts"),
                        auto_trip=bool(body.get("auto_trip", True)),
                        batch_id=(
                            body.get("batch_id")
                            or body.get("submission_id")
                            or body.get("idempotency_key")
                        ),
                        default_station_id=body.get("station_id") or body.get("station"),
                    )
                    self._send_json(HTTPStatus.OK, result)
                    return

                if path == "/api/v1/brass/eval/uplift":
                    result = pipeline.evaluate_uplift(
                        control_raw=body.get("control_records", []),
                        treatment_raw=body.get("treatment_records", []),
                    )
                    self._send_json(HTTPStatus.OK, result)
                    return

                if path == "/api/v1/brass/policy/publish":
                    transition = pipeline.registry.publish_experiment(
                        exp_id=str(body["exp_id"]),
                        layer_id=str(body["layer_id"]),
                        control_arm=str(body["control_arm"]),
                        payload=dict(body.get("payload", {})),
                        expected_version=int(body["expected_version"]),
                        status=str(body.get("status", "ACTIVE")),
                        reason=str(body.get("reason", "api_publish")),
                    )
                    self._send_json(HTTPStatus.OK, transition.to_dict())
                    return

                if path == "/api/v1/brass/policy/rollback":
                    transition = pipeline.registry.rollback_experiment(
                        exp_id=str(body["exp_id"]),
                        target_version=int(body["target_version"]),
                        expected_version=int(body["expected_version"]),
                        reason=str(body.get("reason", "api_rollback")),
                    )
                    self._send_json(HTTPStatus.OK, transition.to_dict())
                    return

                if path == "/api/v1/brass/ledger/export":
                    output_path = str(body.get("output_path") or "data/ledger_export.json")
                    export_res = pipeline.ledger.export_atomic_json(output_path)
                    self._send_json(HTTPStatus.OK, export_res.to_dict())
                    return

                self._send_json(HTTPStatus.NOT_FOUND, {"error": "NOT_FOUND", "path": path})
            except VersionConflictError as exc:
                self._send_json(
                    HTTPStatus.CONFLICT,
                    {
                        "error": "VERSION_CONFLICT",
                        "detail": str(exc),
                        "expected_version": exc.expected_version,
                        "actual_version": exc.actual_version,
                    },
                )
            except LedgerTamperError as exc:
                self._send_json(HTTPStatus.CONFLICT, {"error": "LEDGER_TAMPERED", "detail": str(exc)})
            except (KeyError, ValueError, TypeError) as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "BAD_REQUEST", "detail": str(exc)})

    return BrassHornHandler


def build_server(
    host: str = "0.0.0.0",
    port: int = 8000,
    db_path: str | None = None,
) -> tuple[ThreadingHTTPServer, BrassLappingABPipeline]:
    pipeline = BrassLappingABPipeline(db_path=db_path)
    handler_cls = make_handler_class(pipeline)
    httpd = ThreadingHTTPServer((host, port), handler_cls)
    return httpd, pipeline


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Brass Horn A/B Dispatch HTTP API Server")
    parser.add_argument("--host", default=os.environ.get("BRASS_AB_HOST", "0.0.0.0"))
    parser.add_argument("--port", type=int, default=int(os.environ.get("BRASS_AB_PORT", "8000")))
    parser.add_argument("--db-path", default=os.environ.get("BRASS_AB_DB_PATH"))
    args = parser.parse_args(argv)

    httpd, pipeline = build_server(host=args.host, port=args.port, db_path=args.db_path)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
        pipeline.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
