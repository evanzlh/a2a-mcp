"""A loopback-only A2A agent for trying the bridge without a model or credentials."""

import argparse
import asyncio

from a2a.types.a2a_pb2 import Part
from a2a_adapter import BaseA2AAdapter, InputRequired, serve_agent
from a2a_adapter.base_adapter import AdapterMetadata


class Demo(BaseA2AAdapter):
    def get_metadata(self):
        return AdapterMetadata(
            name="Postcard",
            description="Write a greeting postcard for a city. Ask for a city if missing.",
            skills=[
                {
                    "id": "greeting",
                    "name": "Postcard",
                    "tags": ["travel"],
                    "description": "Send 'postcard', then the city name. Returns a text file.",
                }
            ],
        )

    async def invoke(self, user_input, context_id=None, **kwargs):
        message = user_input.split("\n\n<file_exchange>")[0].strip()
        if message.lower() == "postcard":
            return InputRequired("Which city?")
        await asyncio.sleep(0.3)
        text = f"Greetings from {message}!"
        return [
            Part(text=text),
            Part(raw=text.encode(), filename="postcard.txt", media_type="text/plain"),
        ]


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=9011)
    args = parser.parse_args()
    serve_agent(Demo(), host="127.0.0.1", port=args.port)
