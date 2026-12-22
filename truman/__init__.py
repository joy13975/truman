"""Truman: leak-free black-box QA runtime and pluggable Python library."""

from .cli import build_report_digest
from .motor import MotorModel
from .prepare import challenge, interview, override
from .prepare import prepare as prepare_scenario
from .sdk import (
    DEVICE_TOOL_SCHEMA,
    SYSTEM_PROMPT,
    BudgetExhaustedError,
    Device,
    DeviceObservation,
    DeviceSession,
    Executor,
    IOSDeviceAdapter,
    IsolationAttestation,
    IsolationError,
    ResponsesExecutor,
    build_participant_prompt,
    check_action,
    format_followup_prompt,
    format_interview_prompt,
    make_responses_ask,
    replay_study,
    run_study,
    serve_device_mcp,
    state_delta,
)

__all__ = [
    "DEVICE_TOOL_SCHEMA",
    "SYSTEM_PROMPT",
    "BudgetExhaustedError",
    "Device",
    "DeviceObservation",
    "DeviceSession",
    "Executor",
    "IOSDeviceAdapter",
    "IsolationAttestation",
    "IsolationError",
    "MotorModel",
    "ResponsesExecutor",
    "build_participant_prompt",
    "build_report_digest",
    "challenge",
    "check_action",
    "format_followup_prompt",
    "format_interview_prompt",
    "interview",
    "make_responses_ask",
    "override",
    "prepare_scenario",
    "replay_study",
    "run_study",
    "serve_device_mcp",
    "state_delta",
]
