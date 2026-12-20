"""Publish completed Pydantic Evals reports through the Phoenix REST and OTLP APIs."""

import base64
import fcntl
import json
import logging
import os
import re
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlencode, urlsplit
from uuid import uuid4

import httpx
from agent.observability.tracing import trace_provider
from google.protobuf.descriptor import FieldDescriptor
from opentelemetry import context, trace
from opentelemetry.exporter.otlp.proto.common.trace_encoder import encode_spans
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import (
    ExportTraceServiceRequest,
    ExportTraceServiceResponse,
)
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

BUNDLE = "phoenix-v1.json"
logger = logging.getLogger("agent_evals.phoenix")


class PhoenixError(Exception):
    """A user-facing error whose text contains no credentials or HTTP response bodies."""


@dataclass(frozen=True)
class Settings:
    url: str
    phoenix_key: str = field(repr=False)
    anthropic_key: str | None = field(default=None, repr=False)
    openai_key: str | None = field(default=None, repr=False)

    @classmethod
    def load(
        cls,
        path: Path | None = None,
        *,
        running: bool,
        provider: str = "anthropic",
        anthropic_judge: bool = False,
    ):
        path = path or Path.home() / ".config/stakehold/evals.json"
        try:
            values = json.loads(path.read_text())
        except OSError, ValueError:
            raise PhoenixError(f"Create {path} as described in the eval README") from None
        if not isinstance(values, dict):
            raise PhoenixError("The eval settings must be a JSON object")
        url = values.get("phoenix_url", "http://127.0.0.1:6006")
        try:
            parsed = urlsplit(url)
            valid_url = (
                parsed.scheme in ("http", "https")
                and parsed.hostname
                and parsed.port != 0
                and parsed.username is None
                and not (parsed.query or parsed.fragment)
                and isinstance(url, str)
                and not any(char.isspace() for char in url)
            )
        except AttributeError, TypeError, ValueError:
            valid_url = False
        if not valid_url:
            raise PhoenixError("Set phoenix_url to an HTTP(S) URL without embedded credentials")
        required = ["phoenix_api_key"]
        if running:
            if provider == "openai":
                required.append("openai_api_key")
            if provider != "openai" or anthropic_judge:
                required.append("anthropic_api_key")
        for key in required:
            value = values.get(key)
            if (
                not isinstance(value, str)
                or not value.isascii()
                or not all(33 <= ord(char) <= 126 for char in value)
                or not value
            ):
                raise PhoenixError(f"Set {key} in {path}")
        return cls(
            url.rstrip("/"),
            values["phoenix_api_key"],
            values.get("anthropic_api_key") if "anthropic_api_key" in required else None,
            values.get("openai_api_key") if "openai_api_key" in required else None,
        )


class Capture:
    """Keep local spans and case timings until the finished reports can be saved together."""

    def __init__(self, settings: Settings):
        self.secrets = tuple(
            sorted(
                filter(None, (settings.phoenix_key, settings.anthropic_key, settings.openai_key)),
                key=len,
                reverse=True,
            )
        )
        self.exporter = InMemorySpanExporter()
        self.provider = trace_provider("agent-evals", SimpleSpanProcessor(self.exporter))
        self.tracer = self.provider.get_tracer("agent_evals")
        self.attempts = {}

    def redact(self, value):
        if isinstance(value, str):
            for secret in self.secrets:
                value = value.replace(secret, "[redacted]")
        elif isinstance(value, list):
            value = [self.redact(item) for item in value]
        elif isinstance(value, dict):
            value = {self.redact(key): self.redact(item) for key, item in value.items()}
        return value

    @contextmanager
    def redacted_logs(self):
        redact = self.redact

        class Redact(logging.Filter):
            def filter(self, record):
                # Return a copy so test or application handlers don't mutate each other's records.
                safe = logging.makeLogRecord(record.__dict__)
                safe.msg, safe.args = redact(record.getMessage()), ()
                if record.exc_info:
                    safe.exc_text = redact(logging.Formatter().formatException(record.exc_info))
                    safe.exc_info = None
                return safe

        filter_ = Redact()
        handlers = tuple(logging.getLogger().handlers)
        for handler in handlers:
            handler.addFilter(filter_)
        try:
            yield
        finally:
            for handler in handlers:
                handler.removeFilter(filter_)

    def begin(self, suite, name):
        span = self.tracer.start_span(
            "eval.case",
            context=context.Context(),
            attributes={"eval.suite": suite, "eval.case": name},
        )
        token = context.attach(trace.set_span_in_context(span))
        return span, token, datetime.now(UTC).isoformat()

    def end(self, suite, result, state):
        span, token, started = state
        span.end()
        context.detach(token)
        if result is not None:
            self.attempts[suite, result.name] = {
                "trace_id": f"{span.get_span_context().trace_id:032x}",
                "start_time": started,
                "end_time": datetime.now(UTC).isoformat(),
            }

    def record(self, suite, record):
        safe = self.redact
        return replace(
            record,
            trace_id=self.attempts[suite, record.run]["trace_id"],
            error=safe(record.error),
            messages=tuple(map(safe, record.messages)),
            answers=tuple(map(safe, record.answers)),
            tools_called=tuple(map(safe, record.tools_called)),
            grades={
                safe(name): replace(grade, reason=safe(grade.reason))
                for name, grade in record.grades.items()
            },
        )

    def _redact_span_strings(self, message):
        for descriptor, value in message.ListFields():
            if descriptor.type == FieldDescriptor.TYPE_MESSAGE:
                for child in value if descriptor.is_repeated else (value,):
                    self._redact_span_strings(child)
            elif descriptor.type == FieldDescriptor.TYPE_STRING:
                if descriptor.is_repeated:
                    value[:] = [self.redact(item) for item in value]
                else:
                    setattr(message, descriptor.name, self.redact(value))

    def save(self, result):
        suites = []
        for suite in result.suites:
            if suite.json_path is None:
                continue
            report = json.loads(suite.json_path.read_text())
            metadata = report["metadata"]
            runs = []
            examples = {}
            for row in report["runs"]:
                case = row["case"]
                examples[case] = {"case": case, "messages": row["messages"]}
                # Pydantic Evals gives repeats a numeric suffix. Preserve its order above 9.
                match = (
                    re.search(r" \[(\d+)/\d+\]$", row["run"]) if metadata["repeats"] > 1 else None
                )
                runs.append(
                    {
                        **{
                            key: row[key]
                            for key in ("case", "answers", "status", "error", "grades")
                        },
                        **self.attempts[metadata["suite"], row["run"]],
                        "repetition_number": int(match[1]) if match else 1,
                    }
                )
            trace_ids = {int(row["trace_id"], 16) for row in runs}
            spans = [
                span
                for span in self.exporter.get_finished_spans()
                if span.context.trace_id in trace_ids
            ]
            encoded = encode_spans(spans)
            self._redact_span_strings(encoded)
            suites.append(
                self.redact(
                    {
                        "publication_id": uuid4().hex,
                        "metadata": metadata,
                        "examples": list(examples.values()),
                        "runs": runs,
                    }
                )
                | {"otlp": base64.b64encode(encoded.SerializeToString()).decode("ascii")}
            )
        temporary = result.run_dir / (BUNDLE + ".tmp")
        with os.fdopen(
            os.open(temporary, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "w"
        ) as file:
            json.dump({"version": 1, "suites": suites}, file)
        temporary.replace(result.run_dir / BUNDLE)


class Publisher:
    def __init__(self, settings, client):
        self.settings = settings
        self.client = client

    def request(self, method, path, *, allowed=(), **kwargs):
        try:
            response = self.client.request(method, path, **kwargs)
        except httpx.RequestError:
            raise PhoenixError(
                "Phoenix is unavailable. Check phoenix_url and start Phoenix"
            ) from None
        status = response.status_code
        if status in allowed or response.is_success:
            return response
        if status in (401, 403):
            raise PhoenixError("Phoenix rejected the API key. Check phoenix_api_key and its access")
        raise PhoenixError(f"Phoenix returned HTTP {status} during {method} {path}")

    def data(self, method, path, **kwargs):
        return self.request(method, path, **kwargs).json()["data"]

    def pages(self, path, **params):
        while True:
            page = self.request("GET", path, params=params).json()
            yield from page["data"]
            cursor = page.get("next_cursor")
            if not cursor:
                return
            params["cursor"] = cursor

    def check(self):
        try:
            datasets = self.data("GET", "/v1/datasets", params={"limit": 1})
        except ValueError, KeyError, TypeError:
            raise PhoenixError("Check that phoenix_url points to the Phoenix REST API") from None
        if not isinstance(datasets, list):
            raise PhoenixError("Check that phoenix_url points to the Phoenix REST API")

    def dataset(self, name, examples):
        def lookup():
            return next(
                (row["id"] for row in self.pages("/v1/datasets", name=name) if row["name"] == name),
                None,
            )

        dataset_id = lookup()
        if dataset_id is None:
            response = self.request(
                "POST",
                "/v1/datasets/upload",
                params={"sync": "true"},
                allowed=(409,),
                json={"name": name, "action": "create", "inputs": examples},
            )
            dataset_id = (
                lookup() if response.status_code == 409 else response.json()["data"]["dataset_id"]
            )
        if dataset_id is None:
            raise PhoenixError("Phoenix did not return the dataset after creation")
        return dataset_id

    def experiment(self, dataset_path, suite, version_id):
        metadata = suite["metadata"]
        publication_id = suite["publication_id"]
        path = f"{dataset_path}/experiments"
        existing = next(
            (
                row
                for row in self.pages(path)
                if row["metadata"].get("publication_id") == publication_id
            ),
            None,
        )
        if existing is not None:
            return existing
        return self.data(
            "POST",
            path,
            json={
                "name": (
                    f'{metadata["catalogue_id"]} · {metadata["started_at"]} · {publication_id[:8]}'
                ),
                "version_id": version_id,
                "repetitions": metadata["repeats"],
                "metadata": {
                    key: metadata[key]
                    for key in ("suite", "dataset_hash", "catalogue_id", "prompt_hash", "git_sha")
                }
                | {"publication_id": publication_id},
            },
        )

    def traces(self, bundle, project):
        payload = ExportTraceServiceRequest.FromString(base64.b64decode(bundle))
        for resource in payload.resource_spans:
            for attribute in resource.resource.attributes:
                if attribute.key == "openinference.project.name":
                    attribute.value.string_value = project
        response = self.request(
            "POST",
            "/v1/traces",
            content=payload.SerializeToString(),
            headers={"content-type": "application/x-protobuf"},
        )
        partial = ExportTraceServiceResponse.FromString(response.content).partial_success
        if partial.rejected_spans:
            raise PhoenixError("Phoenix rejected some eval spans")

    def suite(self, suite):
        metadata = suite["metadata"]
        dataset_id = self.dataset(
            f'pedro-{metadata["suite"]}-{metadata["dataset_hash"]}', suite["examples"]
        )
        dataset_path = f"/v1/datasets/{dataset_id}"
        examples = self.data("GET", f"{dataset_path}/examples")
        experiment = self.experiment(dataset_path, suite, examples["version_id"])
        if experiment["dataset_version_id"] != examples["version_id"]:
            examples = self.data(
                "GET",
                f"{dataset_path}/examples",
                params={"version_id": experiment["dataset_version_id"]},
            )
        example_ids = {row["input"]["case"]: row["node_id"] for row in examples["examples"]}
        self.traces(suite["otlp"], experiment["project_name"])
        experiment_id = experiment["id"]
        runs_path = f"/v1/experiments/{experiment_id}/runs"
        existing = {
            (row["dataset_example_id"], row["repetition_number"]): row["id"]
            for row in self.pages(runs_path)
        }
        for row in suite["runs"]:
            example_id = example_ids[row["case"]]
            repeat = row["repetition_number"]
            timing = {key: row[key] for key in ("start_time", "end_time")}
            run_id = existing.get((example_id, repeat))
            if run_id is None:
                run_id = self.data(
                    "POST",
                    runs_path,
                    json={
                        "dataset_example_id": example_id,
                        "repetition_number": repeat,
                        "output": {"answers": row["answers"], "status": row["status"]},
                        "error": row["error"],
                        "trace_id": row["trace_id"],
                        **timing,
                    },
                )["id"]
            for name, grade in row["grades"].items():
                self.data(
                    "POST",
                    "/v1/experiment_evaluations",
                    json={
                        "experiment_run_id": run_id,
                        "name": name,
                        "annotator_kind": "LLM" if name.startswith("voice_") else "CODE",
                        "result": {
                            "score": float(grade["passed"]),
                            "label": "pass" if grade["passed"] else "fail",
                            "explanation": grade["reason"],
                        },
                        **timing,
                    },
                )
        query = urlencode({"experimentId": experiment_id})
        return f"{self.settings.url}/datasets/{dataset_id}/compare?{query}"


def phoenix_client(settings, *, transport=None):
    return httpx.Client(
        base_url=settings.url,
        headers={"Authorization": f"Bearer {settings.phoenix_key}"},
        timeout=15,
        trust_env=False,
        transport=transport,
    )


def publish_saved(directory, settings):
    try:
        # Lock the directory itself, so all retries serialize without creating/removing a lock file.
        fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
    except OSError:
        raise PhoenixError("No saved Phoenix bundle in the run directory") from None
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        try:
            bundle = json.loads((directory / BUNDLE).read_text())
            if bundle["version"] != 1 or not isinstance(bundle["suites"], list):
                raise ValueError
        except OSError, ValueError, KeyError, TypeError:
            raise PhoenixError("No valid saved Phoenix bundle in the run directory") from None
        with phoenix_client(settings) as client:
            publisher = Publisher(settings, client)
            for suite in bundle["suites"]:
                logger.info("Publishing suite %s to Phoenix", suite["metadata"]["suite"])
                print(publisher.suite(suite), flush=True)
    finally:
        os.close(fd)
