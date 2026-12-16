import unittest

from llm_gateway import usage_from_payload, usage_from_sse


class UsageParsingTests(unittest.TestCase):
    def test_usage_from_payload(self):
        payload = {"usage": {"prompt_tokens": 120, "completion_tokens": 35, "total_tokens": 155}}
        self.assertEqual(
            usage_from_payload(payload),
            {"prompt_tokens": 120, "completion_tokens": 35, "total_tokens": 155},
        )

    def test_usage_from_sse_uses_final_usage_chunk(self):
        body = (
            b'data: {"choices":[{"delta":{"content":"hello"}}]}\n\n'
            b'data: {"choices":[],"usage":{"prompt_tokens":40,"completion_tokens":10,"total_tokens":50}}\n\n'
            b'data: [DONE]\n\n'
        )
        self.assertEqual(
            usage_from_sse(body),
            {"prompt_tokens": 40, "completion_tokens": 10, "total_tokens": 50},
        )

    def test_usage_missing(self):
        self.assertIsNone(usage_from_payload({"choices": [{"message": {"content": "hello"}}]}))


if __name__ == "__main__":
    unittest.main()
