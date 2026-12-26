from __future__ import annotations

import json
from http.server import BaseHTTPRequestHandler
from urllib.parse import parse_qs, urlparse

from backend.server import render_calculation_page, simulate, substep_trace, upload_weather, weather_preview
from backend.http_response import encode_body
from backend.automatic_regenerator_design import published_designs
from backend.dong_study_api import public_lookup as dong_study_lookup
from backend.regional_temperature import select_temperature


class handler(BaseHTTPRequestHandler):
    def _route(self) -> str:
        parsed = urlparse(self.path)
        requested = parse_qs(parsed.query).get("route", [""])[0].strip("/")
        return f"/api/{requested}" if requested and requested != "calculate" else "/calculate" if requested == "calculate" else parsed.path

    def _send(self, status: int, content_type: str, body: bytes) -> None:
        body,encoding=encode_body(body,content_type,self.headers.get('Accept-Encoding',''))
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Vary", "Accept-Encoding")
        if encoding:self.send_header("Content-Encoding", encoding)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        path = self._route()
        if path in {"/api", "/api/", "/api/health"}:
            from backend.dong_native import kernel, identity
            from backend.annual_kernel import kernel as annual_kernel
            from backend.published_artifacts import manifest
            prepared = manifest()
            body=json.dumps(dict(ok=True,runtime='vercel-python',model='dong-numerical',
                                 revision='R003',webRevision='R020',automaticSizing=True,automaticTemperatureSelection=True,customAnnual=True,annualStepKernel=annual_kernel() is not None,solarSizing='dong30-load-to-ideal-monthly-tes',dongStudyProfile='R012-dong30-fixed-flow-estimated-ntu-v1',
                                 absorberPressure=prepared.get('pressure'),checkedCases=prepared.get('checked'),infeasibleCases=prepared.get('infeasible'),
                                 preparedAnnualCases=len(prepared.get('loads',{})),preparedSolarResponses=len(prepared.get('responses',{})),
                                 nativeKernel=kernel() is not None,kernelIdentity=identity())).encode()
            self._send(200, "application/json; charset=utf-8", body)
            return
        self._send(404, "application/json; charset=utf-8", b'{"error":"Not found"}')

    def do_POST(self) -> None:
        path = self._route()
        try:
            length = int(self.headers.get("Content-Length", "0"))
            raw_body = self.rfile.read(length)
            if path == "/calculate":
                form = parse_qs(raw_body.decode("utf-8"))
                payload = json.loads(form.get("payload", ["{}"]) [0])
                self._send(200, "text/html; charset=utf-8", render_calculation_page(payload))
                return
            if path == "/api/weather-upload":
                response = upload_weather(self.headers, raw_body)
            elif path == "/api/custom-annual":
                from backend.custom_annual import solve
                response = solve(json.loads(raw_body or b"{}"))
            elif path == "/api/temperature-design":
                response = select_temperature(json.loads(raw_body or b"{}"))
            elif path in {"/api/weather-preview", "/api/simulate", "/api/substep-trace", "/api/auto-design", "/api/dong-study"}:
                payload = json.loads(raw_body or b"{}")
                response = dong_study_lookup(payload) if path == "/api/dong-study" else published_designs(payload) if path == "/api/auto-design" else substep_trace(payload) if path == "/api/substep-trace" else weather_preview(payload) if path == "/api/weather-preview" else simulate(payload)
            else:
                self._send(404, "application/json; charset=utf-8", b'{"error":"Not found"}')
                return
            body = json.dumps(response, ensure_ascii=False,separators=(',',':')).encode("utf-8")
            self._send(200, "application/json; charset=utf-8", body)
        except Exception as exc:
            body = json.dumps({"error": str(exc)}, ensure_ascii=False).encode("utf-8")
            self._send(400 if isinstance(exc, ValueError) else 500, "application/json; charset=utf-8", body)
