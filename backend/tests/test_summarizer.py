"""Tests for the summary service and the summary API response."""
import asyncio

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api import summary as summary_api
from app.services import summarizer
from app.services.job_store import JobStatus, job_store

SUMMARY_REPLY = "TITLE: Test Product\nSUMMARY: A short summary.\nTAGS: test, demo\nCONFIDENCE: 0.9"


class StubModel:
    """Records every prompt it receives and answers with a fixed summary."""

    def __init__(self):
        self.prompts = []

    async def ainvoke(self, messages):
        self.prompts.append(messages[-1].content)

        class Reply:
            content = SUMMARY_REPLY

        return Reply()


def run(coro):
    return asyncio.run(coro)


def install_model(monkeypatch):
    model = StubModel()
    monkeypatch.setattr(summarizer, "get_chat_model", lambda: model)
    return model


def document(name, size, marker=None, marker_at=None):
    text = "filler text. " * (size // 13 + 1)
    text = text[:size]
    if marker:
        text = text[:marker_at] + marker + text[marker_at:]
    return {"filename": name, "content": text}


def test_second_document_text_reaches_the_model(monkeypatch):
    """Two 40,000-character documents: the old 50,000-character cut dropped the tail."""
    model = install_model(monkeypatch)
    marker = "SECOND-DOCUMENT-MARKER"
    documents = [
        document("first.md", 40_000),
        document("second.md", 40_000, marker=marker, marker_at=30_000),
    ]

    summary = run(summarizer.summarize_documents(documents))

    assert len(model.prompts) == 1
    assert marker in model.prompts[0]
    assert summary["truncated"] is False
    assert summary["omitted_files"] == []


def test_long_input_is_summarized_in_bounded_batches(monkeypatch):
    """Text above one call budget is split into calls that each fit the budget."""
    model = install_model(monkeypatch)
    documents = [
        document("alpha.md", 80_000, marker="ALPHA-TAIL", marker_at=79_000),
        document("beta.md", 80_000, marker="BETA-TAIL", marker_at=79_000),
    ]

    run(summarizer.summarize_documents(documents))

    map_prompts = model.prompts[:-1]
    reduce_prompt = model.prompts[-1]
    assert len(map_prompts) >= 2
    assert all(len(prompt) <= summarizer.SUMMARY_CALL_CHARS + 200 for prompt in map_prompts)
    joined = "".join(map_prompts)
    assert "ALPHA-TAIL" in joined
    assert "BETA-TAIL" in joined
    assert "A short summary." in reduce_prompt


def test_over_budget_upload_names_the_omitted_documents(monkeypatch):
    """Text beyond the total budget is reported, not dropped without a word."""
    model = install_model(monkeypatch)
    documents = [
        document("one.md", 200_000),
        document("two.md", 200_000),
        document("three.md", 200_000),
    ]

    summary = run(summarizer.summarize_documents(documents))

    assert summary["truncated"] is True
    assert summary["omitted_files"] == ["three.md"]
    assert all(len(prompt) <= summarizer.SUMMARY_CALL_CHARS + 200 for prompt in model.prompts)


def test_summary_route_reports_truncation():
    job_store.create_job("job-truncated", ["/tmp/one.md", "/tmp/three.md"])
    job_store.update_job(
        "job-truncated",
        status=JobStatus.COMPLETED,
        summary={
            "title": "Test Product",
            "content": "A short summary.",
            "tags": ["test"],
            "confidence": 0.9,
            "truncated": True,
            "omitted_files": ["three.md"],
        },
    )

    app = FastAPI()
    app.include_router(summary_api.router)
    with TestClient(app) as client:
        body = client.get("/summary/job-truncated").json()

    assert body["truncated"] is True
    assert body["omitted_files"] == ["three.md"]
    assert body["source_files"] == ["one.md", "three.md"]
