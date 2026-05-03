"""Tiny Flask UI that surfaces the scraper output as a browsable web page."""

from __future__ import annotations

import logging
from flask import Flask, jsonify, render_template, request

import scraper

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)

app = Flask(__name__)


@app.get("/")
def index():
    return render_template("index.html")


@app.get("/api/slots")
def api_slots():
    force = request.args.get("force") in ("1", "true", "yes")
    try:
        payload = scraper.get_slots(force=force)
        return jsonify(payload)
    except scraper.FetchError as exc:
        return jsonify({"error": str(exc)}), 502


if __name__ == "__main__":
    app.run(host="127.0.0.1", port=5000, debug=True)
