"""In-memory HTTPX transport for fictional delivery attempts."""

import httpx


class DeliveryTransport(httpx.MockTransport):
    """Count requests without retaining their URL, headers or message body."""

    def __init__(self, *, lose_next_response=False):
        self.attempts = 0
        self.lose_next_response = lose_next_response
        super().__init__(self._respond)

    def _respond(self, request):
        self.attempts += 1
        if self.lose_next_response:
            self.lose_next_response = False
            raise httpx.ReadTimeout("Fictional response lost after submission.")
        return httpx.Response(200, json={"ok": True, "result": {"message_id": self.attempts}})
