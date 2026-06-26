"""
tools.py — Tool registry and example tools
CtrlGarage · https://ctrlgarage.dev

To add a tool:
  1. Subclass BaseTool
  2. Set name, description, requires_approval, and schema
  3. Implement async execute(args) → ToolResult
  4. Register it: TOOL_REGISTRY["your_tool"] = YourTool()

Tools marked requires_approval=True will pause the agent and wait for
human confirmation before executing. Use this for any irreversible action:
sending emails, writing files, making API calls with side effects, etc.
"""

from __future__ import annotations

import asyncio
import json
import math
from dataclasses import dataclass
from typing import Any


@dataclass
class ToolResult:
    output: str
    error:  bool = False


class BaseTool:
    name:             str
    description:      str
    requires_approval: bool = False
    schema:           dict  # OpenAI function schema

    async def execute(self, args: dict[str, Any]) -> ToolResult:
        raise NotImplementedError


# ── Tool: Calculator ──────────────────────────────────────────────────────────
class CalculatorTool(BaseTool):
    name        = "calculator"
    description = "Evaluate a mathematical expression. Safe, no side effects."
    requires_approval = False
    schema = {
        "name":        "calculator",
        "description": "Evaluate a safe mathematical expression and return the result.",
        "parameters": {
            "type": "object",
            "properties": {
                "expression": {
                    "type":        "string",
                    "description": "The mathematical expression to evaluate, e.g. '2 + 2', 'sqrt(16)', '100 * 0.07'"
                }
            },
            "required": ["expression"]
        }
    }

    async def execute(self, args: dict) -> ToolResult:
        expr = args.get("expression", "")
        # Safe eval — only allow math operations
        allowed_names = {k: v for k, v in math.__dict__.items() if not k.startswith("_")}
        allowed_names.update({"abs": abs, "round": round, "min": min, "max": max})
        try:
            result = eval(expr, {"__builtins__": {}}, allowed_names)  # noqa: S307
            return ToolResult(output=str(result))
        except Exception as e:
            return ToolResult(output=f"Calculation error: {e}", error=True)


# ── Tool: Web Search (stub — wire to your preferred search API) ──────────────
class WebSearchTool(BaseTool):
    name        = "web_search"
    description = "Search the web for current information. Read-only, no side effects."
    requires_approval = False
    schema = {
        "name":        "web_search",
        "description": "Search the web for up-to-date information on a topic.",
        "parameters": {
            "type": "object",
            "properties": {
                "query": {
                    "type":        "string",
                    "description": "The search query"
                },
                "num_results": {
                    "type":        "integer",
                    "description": "Number of results to return (default 5)",
                    "default":     5
                }
            },
            "required": ["query"]
        }
    }

    async def execute(self, args: dict) -> ToolResult:
        query = args.get("query", "")
        # ── Wire your search API here ──
        # Options: Brave Search API, SerpAPI, Tavily, Exa, DuckDuckGo
        # Example with Tavily:
        #   import os
        #   from tavily import TavilyClient
        #   client = TavilyClient(api_key=os.environ["TAVILY_API_KEY"])
        #   results = client.search(query, max_results=args.get("num_results", 5))
        #   return ToolResult(output=json.dumps(results["results"]))
        return ToolResult(
            output=f"[STUB] Search results for '{query}' — wire to Brave/Tavily/SerpAPI in tools.py",
            error=False
        )


# ── Tool: Read file (read-only, no approval needed) ──────────────────────────
class ReadFileTool(BaseTool):
    name        = "read_file"
    description = "Read the contents of a local file. Read-only."
    requires_approval = False
    schema = {
        "name":        "read_file",
        "description": "Read and return the text contents of a file at the given path.",
        "parameters": {
            "type": "object",
            "properties": {
                "path": {
                    "type":        "string",
                    "description": "Absolute or relative path to the file to read"
                }
            },
            "required": ["path"]
        }
    }

    ALLOWED_DIRS = ["/app/workspace", "/tmp/agent"]  # restrict to safe dirs

    async def execute(self, args: dict) -> ToolResult:
        import os
        path = args.get("path", "")
        # Safety: only allow reads from whitelisted directories
        if not any(path.startswith(d) for d in self.ALLOWED_DIRS):
            return ToolResult(output=f"Access denied: path must be under {self.ALLOWED_DIRS}", error=True)
        try:
            with open(path, "r", encoding="utf-8") as f:
                content = f.read(50_000)  # cap at 50k chars
            return ToolResult(output=content)
        except Exception as e:
            return ToolResult(output=f"File read error: {e}", error=True)


# ── Tool: Write file (REQUIRES APPROVAL — irreversible) ──────────────────────
class WriteFileTool(BaseTool):
    name        = "write_file"
    description = "Write content to a file. IRREVERSIBLE — requires human approval."
    requires_approval = True  # ← Agent pauses and asks for human sign-off
    schema = {
        "name":        "write_file",
        "description": "Write text content to a file at the given path. Creates or overwrites the file.",
        "parameters": {
            "type": "object",
            "properties": {
                "path": {
                    "type":        "string",
                    "description": "Path to write to"
                },
                "content": {
                    "type":        "string",
                    "description": "Content to write to the file"
                }
            },
            "required": ["path", "content"]
        }
    }

    ALLOWED_DIRS = ["/app/workspace", "/tmp/agent"]

    async def execute(self, args: dict) -> ToolResult:
        import os
        path    = args.get("path", "")
        content = args.get("content", "")
        if not any(path.startswith(d) for d in self.ALLOWED_DIRS):
            return ToolResult(output=f"Access denied: path must be under {self.ALLOWED_DIRS}", error=True)
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w", encoding="utf-8") as f:
                f.write(content)
            return ToolResult(output=f"Successfully wrote {len(content)} chars to {path}")
        except Exception as e:
            return ToolResult(output=f"File write error: {e}", error=True)


# ── Tool: Send email (REQUIRES APPROVAL — side effect) ───────────────────────
class SendEmailTool(BaseTool):
    name        = "send_email"
    description = "Send an email. IRREVERSIBLE — requires human approval."
    requires_approval = True  # ← Always pause before sending emails
    schema = {
        "name":        "send_email",
        "description": "Send an email to a recipient.",
        "parameters": {
            "type": "object",
            "properties": {
                "to":      {"type": "string",  "description": "Recipient email address"},
                "subject": {"type": "string",  "description": "Email subject line"},
                "body":    {"type": "string",  "description": "Email body (plain text or HTML)"},
            },
            "required": ["to", "subject", "body"]
        }
    }

    async def execute(self, args: dict) -> ToolResult:
        # Wire to your email provider: SendGrid, SES, Resend, SMTP, etc.
        # Example with Resend:
        #   import resend
        #   resend.api_key = os.environ["RESEND_API_KEY"]
        #   r = resend.Emails.send({"from": "agent@yourdomain.com", "to": args["to"], ...})
        to, subject = args.get("to"), args.get("subject")
        return ToolResult(output=f"[STUB] Email to {to} with subject '{subject}' — wire to your email provider in tools.py")


# ── Registry ──────────────────────────────────────────────────────────────────
TOOL_REGISTRY: dict[str, BaseTool] = {
    tool.name: tool for tool in [
        CalculatorTool(),
        WebSearchTool(),
        ReadFileTool(),
        WriteFileTool(),
        SendEmailTool(),
    ]
}
