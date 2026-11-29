"""Metrics are CloudWatch Embedded Metric Format lines (generation-pipeline task 9.1)."""

import json
from typing import Any

import pytest
from lusiform_common import configure_logging

from app import metrics


def lines(capsys: pytest.CaptureFixture[str]) -> list[dict[str, Any]]:
    out = capsys.readouterr().out
    return [json.loads(line) for line in out.splitlines() if line.startswith("{")]


def test_emit_writes_an_embedded_metric_format_line(capsys: pytest.CaptureFixture[str]) -> None:
    configure_logging("lusiform-api", "INFO")
    metrics.emit("PricingApiCalls", dimensions={"Outcome": "ok"})
    (line,) = [entry for entry in lines(capsys) if entry.get("message") == "metric"]
    directive = line["_aws"]["CloudWatchMetrics"][0]
    assert directive["Namespace"] == "Lusiform"
    assert directive["Dimensions"] == [["Service", "Outcome"]]
    assert directive["Metrics"] == [{"Name": "PricingApiCalls", "Unit": "Count"}]
    assert line["PricingApiCalls"] == 1
    assert line["Outcome"] == "ok"
    assert line["Service"] == "lusiform-api"
    assert isinstance(line["_aws"]["Timestamp"], int)


def test_units_and_values(capsys: pytest.CaptureFixture[str]) -> None:
    configure_logging("lusiform-api", "INFO")
    metrics.emit("GenerationJobDuration", 1234.5, unit="Milliseconds")
    (line,) = [entry for entry in lines(capsys) if entry.get("message") == "metric"]
    assert line["GenerationJobDuration"] == 1234.5
    assert line["_aws"]["CloudWatchMetrics"][0]["Metrics"][0]["Unit"] == "Milliseconds"
    assert line["_aws"]["CloudWatchMetrics"][0]["Dimensions"] == [["Service"]]


def test_timing_is_in_milliseconds() -> None:
    import time

    started = time.perf_counter() - 0.25
    assert 249 <= metrics.timing_ms(started) < 1000
