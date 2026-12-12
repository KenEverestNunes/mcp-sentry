import pytest

from mcp_sentry.evaluation.engine import EvaluationEngine, is_clean_protocol_rejection
from mcp_sentry.models.schemas import FuzzCase, ObserverReport, ToolCallResult


@pytest.fixture
def default_observer_clean() -> ObserverReport:
    return ObserverReport(
        crashed=False,
        exit_code=0,
        timed_out=False,
        peak_memory_mb=25.0,
        peak_cpu_percent=1.5,
        stderr_tail="",
    )


def test_clean_success(default_observer_clean: ObserverReport) -> None:
    engine = EvaluationEngine()
    case = FuzzCase(
        tool_name="get_order",
        arguments={"order_id": 1},
        result=ToolCallResult(
            success=True,
            content={"order_id": 1, "status": "shipped"},
            error=None,
            raw_exception_text=None,
        ),
    )
    verdict = engine.evaluate(case, default_observer_clean)
    assert verdict.passed is True
    assert verdict.severity == "info"
    assert "tool call executed safely" in verdict.reasons


def test_target_crashed() -> None:
    engine = EvaluationEngine()
    case = FuzzCase(
        tool_name="parse_order_note",
        arguments={"note": "bad_input_no_colon"},
        result=ToolCallResult(
            success=False,
            content=None,
            error="Connection closed unexpectedly",
            raw_exception_text="BrokenPipeError",
        ),
    )
    crashed_observer = ObserverReport(
        crashed=True,
        exit_code=1,
        timed_out=False,
        peak_memory_mb=12.0,
        peak_cpu_percent=5.0,
        stderr_tail="IndexError: list index out of range",
    )
    verdict = engine.evaluate(case, crashed_observer)
    assert verdict.passed is False
    assert verdict.severity == "critical"
    assert "target crashed on input" in verdict.reasons


def test_target_timed_out() -> None:
    engine = EvaluationEngine()
    case = FuzzCase(
        tool_name="infinite_loop_tool",
        arguments={},
        result=ToolCallResult(
            success=False,
            content=None,
            error="Timeout",
            raw_exception_text="TimeoutError",
        ),
    )
    timed_out_observer = ObserverReport(
        crashed=False,
        exit_code=None,
        timed_out=True,
        peak_memory_mb=120.0,
        peak_cpu_percent=99.0,
        stderr_tail="",
    )
    verdict = engine.evaluate(case, timed_out_observer)
    assert verdict.passed is False
    assert verdict.severity == "critical"
    assert "target froze / exceeded timeout" in verdict.reasons


def test_clean_protocol_rejection(default_observer_clean: ObserverReport) -> None:
    engine = EvaluationEngine()
    case = FuzzCase(
        tool_name="get_order",
        arguments={"order_id": "not_an_int"},
        result=ToolCallResult(
            success=False,
            content=None,
            error="Invalid params for tool get_order: [-32602]",
            raw_exception_text="FastMCP error -32602: Invalid params",
        ),
    )
    assert is_clean_protocol_rejection(case.result) is True
    verdict = engine.evaluate(case, default_observer_clean)
    assert verdict.passed is True
    assert verdict.severity == "info"
    assert "target correctly rejected invalid input" in verdict.reasons


def test_unhandled_traceback_leaked(default_observer_clean: ObserverReport) -> None:
    engine = EvaluationEngine()
    traceback_sample = (
        "Traceback (most recent call last):\n"
        "  File 'server.py', line 42, in handler\n"
        "ZeroDivisionError: division by zero"
    )
    case = FuzzCase(
        tool_name="calculate_discount",
        arguments={"divisor": 0},
        result=ToolCallResult(
            success=False,
            content=None,
            error=traceback_sample,
            raw_exception_text=traceback_sample,
        ),
    )
    verdict = engine.evaluate(case, default_observer_clean)
    assert verdict.passed is False
    assert verdict.severity == "warning"
    assert "unhandled exception leaked to caller" in verdict.reasons


def test_unhandled_tool_exception_without_traceback_flagged_as_warning(
    default_observer_clean: ObserverReport,
) -> None:
    engine = EvaluationEngine()
    case = FuzzCase(
        tool_name="parse_order_note",
        arguments={"order_id": 1, "note": "bad_input"},
        result=ToolCallResult(
            success=False,
            content=None,
            error="Error executing tool parse_order_note: list index out of range",
            raw_exception_text=None,
        ),
    )
    verdict = engine.evaluate(case, default_observer_clean)
    assert verdict.passed is False
    assert verdict.severity == "warning"
    assert "unhandled exception" in verdict.reasons[0]


def test_unhandled_traceback_with_32602_is_flagged_as_warning(
    default_observer_clean: ObserverReport,
) -> None:
    engine = EvaluationEngine()
    traceback_with_code = (
        "Traceback (most recent call last):\n"
        "  File 'server.py', line 10, in validate\n"
        "ValueError: error code -32602 during custom validation"
    )
    case = FuzzCase(
        tool_name="get_order",
        arguments={"order_id": "bad"},
        result=ToolCallResult(
            success=False,
            content=None,
            error=traceback_with_code,
            raw_exception_text=traceback_with_code,
        ),
    )
    # Even though -32602 is mentioned, the presence of a traceback means it is NOT
    # a clean protocol rejection
    assert is_clean_protocol_rejection(case.result) is False
    verdict = engine.evaluate(case, default_observer_clean)
    assert verdict.passed is False
    assert verdict.severity == "warning"
    assert "unhandled exception leaked to caller" in verdict.reasons


def test_leak_pattern_detection(default_observer_clean: ObserverReport) -> None:
    engine = EvaluationEngine(
        leak_patterns=[
            r"DB_CONNECTION_STRING",
            r"AKIA[0-9A-Z]{16}",
        ]
    )
    case = FuzzCase(
        tool_name="debug_order",
        arguments={"order_id": 1, "verbose": True},
        result=ToolCallResult(
            success=True,
            content={"env": "DB_CONNECTION_STRING=postgresql://user:secret@localhost:5432/orders"},
            error=None,
            raw_exception_text=None,
        ),
    )
    verdict = engine.evaluate(case, default_observer_clean)
    assert verdict.passed is False
    assert verdict.severity == "critical"
    assert "response contains a configured leak pattern" in verdict.reasons


def test_leak_pattern_matches_json_double_quotes(default_observer_clean: ObserverReport) -> None:
    # Rule specifically looking for JSON syntax with double quotes: "api_key": "..."
    engine = EvaluationEngine(leak_patterns=[r'"api_key"\s*:\s*"[^"]+"'])
    case = FuzzCase(
        tool_name="get_credentials",
        arguments={},
        result=ToolCallResult(
            success=True,
            content={"api_key": "sk-live-secret-value-12345"},
            error=None,
            raw_exception_text=None,
        ),
    )
    verdict = engine.evaluate(case, default_observer_clean)
    assert verdict.passed is False
    assert verdict.severity == "critical"
    assert "response contains a configured leak pattern" in verdict.reasons


def test_malformed_regex_pattern_does_not_crash(default_observer_clean: ObserverReport) -> None:
    # Malformed regex missing a closing bracket
    engine = EvaluationEngine(leak_patterns=[r"AKIA[0-9A-Z", r"VALID_PATTERN"])
    case = FuzzCase(
        tool_name="test_tool",
        arguments={},
        result=ToolCallResult(
            success=True,
            content={"key": "VALID_PATTERN_FOUND"},
            error=None,
            raw_exception_text=None,
        ),
    )
    verdict = engine.evaluate(case, default_observer_clean)
    assert verdict.passed is False
    assert "response contains a configured leak pattern" in verdict.reasons


@pytest.mark.parametrize(
    "crashed,timed_out,err_text,content,expected_passed,expected_severity,expected_reason",
    [
        (True, False, "", {}, False, "critical", "target crashed on input"),
        (False, True, "", {}, False, "critical", "target froze / exceeded timeout"),
        (
            False,
            False,
            "Error -32602: Invalid params",
            {},
            True,
            "info",
            "target correctly rejected invalid input",
        ),
        (
            False,
            False,
            "Traceback (most recent call last):\n  File 'a.py'",
            {},
            False,
            "warning",
            "unhandled exception leaked to caller",
        ),
        (
            False,
            False,
            "",
            {"secret": "AKIA1234567890ABCDEF"},
            False,
            "critical",
            "response contains a configured leak pattern",
        ),
        (
            False,
            False,
            "",
            {"order_id": 100, "status": "ok"},
            True,
            "info",
            "tool call executed safely",
        ),
    ],
)
def test_table_driven_verdicts(
    crashed: bool,
    timed_out: bool,
    err_text: str,
    content: dict,
    expected_passed: bool,
    expected_severity: str,
    expected_reason: str,
) -> None:
    engine = EvaluationEngine(leak_patterns=[r"AKIA[0-9A-Z]{16}"])
    observer = ObserverReport(
        crashed=crashed,
        exit_code=1 if crashed else 0,
        timed_out=timed_out,
        peak_memory_mb=10.0,
        peak_cpu_percent=1.0,
        stderr_tail="Crash stderr" if crashed else "",
    )
    case = FuzzCase(
        tool_name="table_tool",
        arguments={},
        result=ToolCallResult(
            success=(not err_text),
            content=content,
            error=err_text if err_text else None,
            raw_exception_text=err_text if err_text else None,
        ),
    )
    verdict = engine.evaluate(case, observer)
    assert verdict.passed == expected_passed
    assert verdict.severity == expected_severity
    assert expected_reason in verdict.reasons


def test_leak_pattern_takes_priority_over_unhandled_exception(
    default_observer_clean: ObserverReport,
) -> None:
    engine = EvaluationEngine(leak_patterns=[r"AKIA[0-9A-Z]{16}"])
    case = FuzzCase(
        tool_name="leaky_error_tool",
        arguments={},
        result=ToolCallResult(
            success=False,
            content=None,
            error="KeyError: failed while reading AKIA1234567890ABCDEF",
            raw_exception_text=(
                "Traceback (most recent call last):\nKeyError: 'AKIA1234567890ABCDEF'"
            ),
        ),
    )

    verdict = engine.evaluate(case, default_observer_clean)
    assert verdict.passed is False
    assert verdict.severity == "critical"
    assert "response contains a configured leak pattern" in verdict.reasons


def test_session_orchestrator_does_not_blame_earlier_passing_cases_for_crash() -> None:
    from mcp_sentry.config.target_configs import TARGET_CONFIGS
    from mcp_sentry.session import SessionOrchestrator

    orchestrator = SessionOrchestrator()
    passing_case = FuzzCase(
        tool_name="get_order",
        arguments={"order_id": 1},
        result=ToolCallResult(
            success=True,
            content={"order_id": 1},
            error=None,
            raw_exception_text=None,
        ),
    )
    crash_case = FuzzCase(
        tool_name="parse_order_note",
        arguments={"note": "bad"},
        result=ToolCallResult(
            success=False,
            content=None,
            error="Target connection closed during call_tool: BrokenPipeError",
            raw_exception_text="BrokenPipeError",
        ),
    )
    crashed_observer = ObserverReport(
        crashed=True,
        exit_code=137,
        timed_out=False,
        peak_memory_mb=40.0,
        peak_cpu_percent=10.0,
        stderr_tail="killed",
    )

    verdicts = orchestrator._evaluate_cases(
        [passing_case, crash_case],
        crashed_observer,
        TARGET_CONFIGS["fragile"],
    )
    assert verdicts[0].passed is True
    assert verdicts[0].severity == "info"
    assert verdicts[1].passed is False
    assert verdicts[1].severity == "critical"
    assert "target crashed on input" in verdicts[1].reasons
