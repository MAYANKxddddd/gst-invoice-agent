import httpx
import pytest

from invoice_agent import llm


def client(monkeypatch, *replies):
    """A model server that gives these replies in turn. An exception is raised instead."""
    queue, waits = list(replies), []
    monkeypatch.setattr(llm.time, "sleep", waits.append)

    def handle(request):
        reply = queue.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply

    chat = llm.OpenAICompatible("http://model/v1", "m")
    chat._http = httpx.Client(transport=httpx.MockTransport(handle))
    return chat, waits, queue


GOOD = httpx.Response(200, json={"choices": [{"message": {"content": "hi"}}]})


def test_busy_server_is_retried_with_longer_waits(monkeypatch):
    replies = (httpx.Response(429), httpx.ConnectError("down"), GOOD)
    chat, waits, _ = client(monkeypatch, *replies)
    assert chat.complete([])["content"] == "hi"
    assert waits == [2, 4]


def test_a_timeout_is_not_retried(monkeypatch):
    chat, waits, left = client(monkeypatch, httpx.ReadTimeout("slow"), GOOD)
    with pytest.raises(llm.ModelTimeout):
        chat.complete([])
    assert (waits, left) == ([], [GOOD])


def test_a_refused_request_is_not_retried(monkeypatch):
    chat, _, left = client(monkeypatch, httpx.Response(400), GOOD)
    with pytest.raises(llm.ModelError, match="400"):
        chat.complete([])
    assert left == [GOOD]
