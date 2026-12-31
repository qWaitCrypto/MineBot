"""Pair low-effort Chat requests from a capture. Never execute returned calls.

python -m tools.levers.idle_replay model-inputs.jsonl.gz 15 85 91 [--compact] [--disable-thinking] [--send]
--send sends the selected history to the configured provider. Output contains no prompt or code.
"""
from __future__ import annotations

import argparse
import json
import os
import time
from unittest.mock import Mock

from agents.models.chatcmpl_converter import Converter
from agents.models.openai_chatcompletions import _to_dump_compatible
from jsonschema import Draft202012Validator
from openai import OpenAI, OpenAIError

from minebot.app import body_program
from minebot.app.chat_usage import without_thinking
from minebot.app.context_compaction import single_delivery
from minebot.app.phase1_runtime import Phase1RuntimeConfig, build_phase1_registry
from tools.levers.fixed_context import read_capture


def program_specs():
    body = Mock(bot_name="Replay")
    return body_program.program_functions(build_phase1_registry(body, Phase1RuntimeConfig(body_provider="real_client")))


def preflight(call, schemas, specs):
    name = call["name"]
    if name not in schemas:
        return "unknown_tool"
    try:
        args = json.loads(call["arguments"])
    except (ValueError, TypeError):
        return "invalid_json"
    if not Draft202012Validator(schemas[name]).is_valid(args):
        return "invalid_arguments"
    if name == "run_body_program":
        _, errors = body_program.validate_program(args["code"], specs)
        if errors:
            return "program_invalid"
    return "valid"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("capture")
    parser.add_argument("indices", type=int, nargs="+")
    parser.add_argument("--caps", type=int, nargs="+", default=[4096, 32000])
    parser.add_argument("--compact", action="store_true")
    parser.add_argument("--disable-thinking", action="store_true",
                        help="Use the DeepSeek Chat thinking switch instead of low reasoning effort.")
    parser.add_argument("--send", action="store_true")
    args = parser.parse_args()
    model = os.environ.get("MINEBOT_LLM_MODEL")
    url = os.environ.get("MINEBOT_LLM_BASE_URL")
    if args.send and not (model and url and os.environ.get("MINEBOT_LLM_API_KEY")):
        parser.error("Set MINEBOT_LLM_MODEL, MINEBOT_LLM_BASE_URL and MINEBOT_LLM_API_KEY")
    client = OpenAI(base_url=url, api_key=os.environ["MINEBOT_LLM_API_KEY"], max_retries=0) if args.send else None
    options = ({"extra_body": {"thinking": {"type": "disabled"}}} if args.disable_thinking
               else {"reasoning_effort": "low"})
    specs = program_specs()
    pending = set(args.indices)
    tools = []
    for i, row in enumerate(read_capture(args.capture), 1):
        if "tools" in row:
            tools = [{"type": "function", "function": tool} for tool in row["tools"]]
        if i not in pending:
            continue
        pending.remove(i)
        items = single_delivery(row["input"]) if args.compact else row["input"]
        messages = _to_dump_compatible(Converter.items_to_messages(
            without_thinking(items), model=model or "replay", base_url=url, should_replay_reasoning_content=None,
            strict_feature_validation=False))
        messages.insert(0, {"role": "system", "content": row["system_prompt"]})
        schemas = {t["function"]["name"]: t["function"]["parameters"] for t in tools}
        for cap in (args.caps if len(pending) % 2 == 0 else reversed(args.caps)):
            result = {"index": i, "cap": cap, "compact": args.compact, "messages": len(messages)}
            result["thinking_disabled"] = args.disable_thinking
            if client:
                start = time.monotonic()
                try:
                    out = client.chat.completions.create(model=model, messages=messages, tools=tools,
                                                         max_tokens=cap, timeout=155, **options)
                    choice = out.choices[0]
                    checks = [preflight(c.function.model_dump(), schemas, specs) for c in choice.message.tool_calls or []]
                    details = out.usage.completion_tokens_details if out.usage else None
                    result.update(finish=choice.finish_reason, checks=checks,
                                  reasoning_tokens=getattr(details, "reasoning_tokens", None),
                                  input_tokens=out.usage.prompt_tokens if out.usage else None,
                                  output_tokens=out.usage.completion_tokens if out.usage else None)
                except OpenAIError as exc:
                    result["error"] = type(exc).__name__
                result["seconds"] = round(time.monotonic() - start, 3)
            print(json.dumps(result), flush=True)
        if not pending:
            break
    if pending:
        parser.error(f"Missing capture rows: {sorted(pending)}")


if __name__ == "__main__":
    main()
