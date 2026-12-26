from __future__ import annotations

import sys
from types import SimpleNamespace
from unittest.mock import Mock, call

import locdex.runtime.llama_cpp as runtime_module
from locdex.runtime.hardware import HardwareProfile
from locdex.runtime.llama_cpp import InferencePlan


def test_plan_inference_for_cpu_smoke(monkeypatch, tmp_path):
    model = tmp_path / "smoke.gguf"
    model.write_bytes(b"gguf")

    monkeypatch.setattr(runtime_module, "selected_model_key", lambda: "smoke")
    monkeypatch.setattr(runtime_module, "installed_model_path", lambda key: model)
    monkeypatch.setattr(
        runtime_module,
        "runtime_status",
        lambda hardware: SimpleNamespace(
            installed=True,
            import_ok=True,
            healthy=True,
            active_backend="cpu",
            reason="ready",
        ),
    )

    hardware = HardwareProfile(
        "Windows",
        "AMD64",
        4,
        7.7,
        2.0,
        "cpu",
        cpu_name="Intel Test",
        physical_cpu_count=2,
    )
    plan = runtime_module.plan_inference(hardware=hardware)
    assert plan.model_key == "smoke"
    assert plan.n_ctx == 4096
    assert plan.n_threads == 2
    assert plan.n_gpu_layers == 0


def test_session_retries_same_model_on_cpu_after_gpu_load_failure(monkeypatch):
    plan = InferencePlan(
        model_key="smoke",
        model_path="smoke.gguf",
        backend="cuda",
        n_ctx=4096,
        n_threads=2,
        n_gpu_layers=-1,
        max_tokens=32,
        temperature=0.1,
    )
    monkeypatch.setattr(runtime_module, "plan_inference", lambda **kwargs: plan)

    cpu_model = Mock()
    cpu_model.create_chat_completion.return_value = {
        "choices": [{"message": {"content": "ready"}}],
    }
    load = Mock(side_effect=[RuntimeError("GPU unavailable"), cpu_model])
    monkeypatch.setitem(sys.modules, "llama_cpp", SimpleNamespace(Llama=load))

    session = runtime_module.LlamaCppSession()
    result = session.chat([{"role": "user", "content": "ping"}])

    common = {"model_path": "smoke.gguf", "n_ctx": 4096, "n_threads": 2, "verbose": False}
    assert load.call_args_list == [
        call(**common, n_gpu_layers=-1),
        call(**common, n_gpu_layers=0),
    ]
    assert result["text"] == "ready"


def test_run_prompt_returns_chat_text(monkeypatch):
    plan = InferencePlan(
        model_key="smoke",
        model_path="smoke.gguf",
        backend="cpu",
        n_ctx=4096,
        n_threads=2,
        n_gpu_layers=0,
        max_tokens=32,
        temperature=0.1,
    )

    class FakeLlama:
        def create_chat_completion(self, **kwargs):
            return {
                "choices": [{"message": {"content": "LOCDEX_OK"}}],
                "usage": {"prompt_tokens": 4, "completion_tokens": 2},
            }

    monkeypatch.setattr(runtime_module, "plan_inference", lambda **kwargs: plan)
    monkeypatch.setattr(runtime_module, "_load_llama", lambda supplied_plan: FakeLlama())

    result = runtime_module.run_prompt("Reply exactly: LOCDEX_OK")
    assert result["text"] == "LOCDEX_OK"
    assert result["model"] == "smoke"
    assert result["backend"] == "cpu"


def test_persistent_session_uses_json_schema_mode(monkeypatch):
    plan = InferencePlan(
        model_key="smoke",
        model_path="smoke.gguf",
        backend="cpu",
        n_ctx=4096,
        n_threads=2,
        n_gpu_layers=0,
        max_tokens=128,
        temperature=0.0,
    )

    class FakeLlama:
        def __init__(self):
            self.calls = 0
            self.last_kwargs = None

        def create_chat_completion(self, **kwargs):
            self.calls += 1
            self.last_kwargs = kwargs
            return {
                "choices": [
                    {
                        "message": {
                            "content": '{"action":"final","summary":"done"}'
                        }
                    }
                ]
            }

    fake = FakeLlama()
    monkeypatch.setattr(runtime_module, "plan_inference", lambda **kwargs: plan)
    monkeypatch.setattr(runtime_module, "_load_llama", lambda supplied_plan: fake)

    session = runtime_module.LlamaCppSession(model_key="smoke")
    schema = {
        "type": "object",
        "properties": {"action": {"type": "string"}},
        "required": ["action"],
    }
    decision = session.json_completion(
        [{"role": "user", "content": "finish"}],
        schema,
    )

    assert decision["action"] == "final"
    assert fake.calls == 1
    assert fake.last_kwargs["response_format"] == {
        "type": "json_object",
        "schema": schema,
    }
