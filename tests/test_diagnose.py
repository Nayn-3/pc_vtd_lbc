import json
from pathlib import Path

import pc_bot.diagnose as diagnose


class Response:
    def __init__(self, status, body, content_type):
        self.status_code = status
        self.text = body
        self.headers = {"Content-Type": content_type}


PAGE = (Path(__file__).parent / "fixtures" / "vinted_catalog_page.html").read_text("utf-8")


class Session:
    def __init__(self):
        self.cookies = {"access_token_web": "x", "datadome": "y"}

    def get(self, url, **kwargs):
        if "api/v2" in url:
            return Response(404, json.dumps({"code": 404, "message": "not found"}),
                            "application/json")
        if "leboncoin" in url:
            return Response(403, '<script src="https://ct.captcha-delivery.com/c.js">',
                            "text/html")
        return Response(200, PAGE + '<a href="/api/v2/catalog/items">', "text/html")

    def post(self, url, **kwargs):
        return Response(200, json.dumps({"ads": [{}, {}], "total": 2}), "application/json")

    def close(self):
        pass


def test_report_summarises_each_check(tmp_path, monkeypatch):
    monkeypatch.setattr(diagnose, "PAUSE", 0)
    monkeypatch.setattr(diagnose, "_session", lambda impersonate, proxy: Session())
    report = tmp_path / "diag.txt"
    lines = diagnose.run_diagnostic(report_path=report, impersonations=["chrome"],
                                    echo=lambda text: None)
    text = "\n".join(lines)
    assert "access_token_web, datadome" in text
    assert "HTTP 404" in text and "not found" in text
    assert "flux Next.js" in text
    assert "CAPTCHA DataDome" in text
    assert "2 ads" in text
    assert "vinted extraction            2 trouvées, 2 lisibles" in text
    assert "RTX 3070 FE" in text
    assert "/api/v2/catalog/items" in text
    assert report.read_text(encoding="utf-8").startswith("curl_cffi")


def test_unsupported_impersonation_is_reported(tmp_path, monkeypatch):
    def broken(impersonate, proxy):
        raise ValueError("impersonate non supporté")

    monkeypatch.setattr(diagnose, "_session", broken)
    lines = diagnose.run_diagnostic(report_path=tmp_path / "d.txt", impersonations=["x"],
                                    echo=lambda text: None)
    assert any("indisponible" in line for line in lines)
