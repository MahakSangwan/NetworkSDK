"""Keep the device's address out of live-test failure reports.

Live output is pasted back for review (D55). Log lines printed by the
tests already show `<host>`, but a failure report also carries tracebacks
(`FortiGate(host=...)`, exception messages) and pytest's captured logs,
which this hook masks the same way.
"""

import os
from collections.abc import Generator

import pytest


@pytest.hookimpl(wrapper=True)
def pytest_runtest_makereport(
    item: pytest.Item, call: pytest.CallInfo[None]
) -> Generator[None, pytest.TestReport, pytest.TestReport]:
    report = yield
    host = os.environ.get("NETSDK_FGT_HOST")
    if not host:
        return report
    if report.longrepr is not None:
        text = str(report.longrepr)
        if host in text:
            report.longrepr = text.replace(host, "<host>")
    report.sections = [(name, content.replace(host, "<host>")) for name, content in report.sections]
    return report
