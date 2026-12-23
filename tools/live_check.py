"""Check that the real, installed CLI obeys the hook. A scripted model on 127.0.0.1 asks for the commands.

The CLI runs in a temporary home with a dummy key. Real host settings are never read, nothing is
downloaded, and a proxy setting that points nowhere stops traffic to other machines.
Exit codes: 0 passed, 1 failed, 2 wrong arguments, 3 no CLI found.
"""
import argparse
import ctypes
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import queue
import re
import shutil
import signal
import struct
import subprocess
import sys
from tempfile import TemporaryDirectory
import threading
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
from benchmark import MARKER, REPO, private_environment  # noqa: E402

WINDOWS = os.name == "nt"
NO_CLI = 3
MODELS = {"claude": "claude-sonnet-5-6", "codex": "gpt-5.4"}
BUNDLED = {"claude": "anthropic.claude-code-*/resources/native-binary/claude",
           "codex": "openai.chatgpt-*/bin/*/codex"}
# The shell must compute 42, so quoting a command back can never look like running it.
BASH = [('echo "sample `echo ran-$((40+2))`"', True), ('echo "plain-$((40+2))"', False)]
POWERSHELL = [('if ($false) { gh release create sample --notes "sample `x` text" }; "ran-" + (40+2)', True),
              ('"plain-" + (40+2)', False)]


def find_cli(host):
    """Prefer the newest binary of a VS Code extension, then a native one on PATH."""
    found = list((Path.home() / ".vscode/extensions").glob(BUNDLED[host] + (".exe" if WINDOWS else "")))
    if found:
        return max(found, key=lambda p: [int(n) for n in re.findall(r"\d+", str(p.relative_to(Path.home())))])
    # A .cmd wrapper would parse the quotes of our arguments again.
    path = shutil.which(host + ".exe" if WINDOWS else host)
    return Path(path) if path else None


class Processes:
    """Everything started here, and whatever that starts, ends together or at the time limit."""
    def __init__(self, env, cwd, limit):
        self.env, self.cwd, self.deadline, self.started = env, cwd, time.monotonic() + limit, []
        if WINDOWS:
            self.kernel = ctypes.WinDLL("kernel32", use_last_error=True)
            self.kernel.CreateJobObjectW.restype = ctypes.c_void_p
            self.job = ctypes.c_void_p(self.kernel.CreateJobObjectW(None, None))
            # JOBOBJECT_EXTENDED_LIMIT_INFORMATION with KILL_ON_JOB_CLOSE, in case this process is killed.
            size = 144 if ctypes.sizeof(ctypes.c_void_p) == 8 else 112
            limits = struct.pack("<16xI", 0x2000).ljust(size, b"\0")
            if not self.kernel.SetInformationJobObject(self.job, 9, limits, size):
                raise ctypes.WinError(ctypes.get_last_error())

    def left(self):
        return max(0.1, self.deadline - time.monotonic())

    def start(self, argv, **pipes):
        proc = subprocess.Popen([str(a) for a in argv], env=self.env, cwd=self.cwd,
                                start_new_session=not WINDOWS, **pipes)
        self.started.append(proc)
        if WINDOWS and not self.kernel.AssignProcessToJobObject(self.job, ctypes.c_void_p(int(proc._handle))):
            proc.kill()
            raise OSError("The process could not be tied to this check.")
        return proc

    def run(self, argv):
        """A file takes the output: a pipe could stay open in a forgotten grandchild."""
        output = self.cwd.parent / "output.txt"
        with output.open("wb") as stream:
            code = self.start(argv, stdin=subprocess.DEVNULL, stdout=stream, stderr=stream).wait(self.left())
        return code, output.read_text("utf-8", "replace").strip()

    def end(self):
        if WINDOWS:
            self.kernel.TerminateJobObject(self.job, 1)
            usage = ctypes.create_string_buffer(48)
            for _ in range(100):
                self.kernel.QueryInformationJobObject(self.job, 1, usage, 48, None)
                if not struct.unpack_from("<I", usage, 40)[0]:  # ActiveProcesses
                    break
                time.sleep(0.1)
            self.kernel.CloseHandle(self.job)
        for proc in self.started:
            if not WINDOWS:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except (ProcessLookupError, PermissionError):
                    pass
            proc.wait(10)


def text_of(value):
    """Join the text parts of a tool result."""
    return "\n".join(part.get("text", "") for part in value) if isinstance(value, list) else str(value)


def claude_turn(body, call):
    """Return the results so far and the events of the next answer."""
    parts = [part for message in body["messages"] if isinstance(message.get("content"), list)
             for part in message["content"]]
    results = {p["tool_use_id"]: text_of(p.get("content", "")) for p in parts if p.get("type") == "tool_result"}
    tool = call(len(results)) if body.get("tools") else None
    if tool:
        block = {"type": "tool_use", "id": tool[0], "name": tool[1], "input": {}}
        delta = {"type": "input_json_delta", "partial_json": json.dumps({"command": tool[2], "description": "check"})}
    else:
        block, delta = {"type": "text", "text": ""}, {"type": "text_delta", "text": "done"}
    message = {"id": f"msg_{len(results)}", "type": "message", "role": "assistant", "model": body.get("model"),
               "content": [], "stop_reason": None, "stop_sequence": None,
               "usage": {"input_tokens": 1, "output_tokens": 1}}
    return results, [
        {"type": "message_start", "message": message},
        {"type": "content_block_start", "index": 0, "content_block": block},
        {"type": "content_block_delta", "index": 0, "delta": delta},
        {"type": "content_block_stop", "index": 0},
        {"type": "message_delta", "delta": {"stop_reason": "tool_use" if tool else "end_turn", "stop_sequence": None},
         "usage": {"output_tokens": 1}},
        {"type": "message_stop"}]


def codex_turn(body, call):
    items = body.get("input", [])
    results = {i["call_id"]: text_of(i.get("output", "")) for i in items if str(i.get("type")).endswith("_output")}
    names = [tool.get("name") for tool in body.get("tools", [])]
    # Newer models get one JavaScript tool, listed in the input, and call the shell from there.
    code_mode = "exec" in names or any(i.get("type") == "additional_tools" for i in items)
    tool = call(len(results)) if names or code_mode else None
    if not tool:
        item = {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "done"}]}
    elif code_mode:
        script = f"text(JSON.stringify(await tools.exec_command({json.dumps({'cmd': tool[2]})})));"
        item = {"type": "custom_tool_call", "call_id": tool[0], "namespace": "functions", "name": "exec", "input": script}
    else:
        name, key = ("exec_command", "cmd") if "exec_command" in names else ("shell_command", "command")
        item = {"type": "function_call", "call_id": tool[0], "name": name, "arguments": json.dumps({key: tool[2]})}
    usage = {"input_tokens": 1, "input_tokens_details": None, "output_tokens": 1, "output_tokens_details": None,
             "total_tokens": 2}
    return results, [{"type": "response.created", "response": {"id": "r"}},
                     {"type": "response.output_item.done", "item": item},
                     {"type": "response.completed", "response": {"id": "r", "usage": usage}}]


def serve(host, calls):
    """Start the scripted model. Its `results` hold what the CLI told the model about each call."""
    turn, route = (claude_turn, "/v1/messages") if host == "claude" else (codex_turn, "/v1/responses")

    def call(index):
        return (f"call_{index}", *calls[index][:2]) if index < len(calls) else None

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def answer(self, status, data=b""):
            self.send_response(status)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_POST(self):
            raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            if self.path.split("?")[0] != route:
                return self.answer(404)
            results, events = turn(json.loads(raw), call)
            self.server.results.update(results)
            stream = "".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in events)
            self.answer(200, stream.encode())

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.results = {}
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def trust_codex_hook(cli, processes):
    """Accept the temporary registration through the app-server, as /hooks does for a user."""
    server = processes.start([cli, "app-server"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                             stderr=subprocess.DEVNULL)
    lines = queue.Queue()
    threading.Thread(target=lambda: [lines.put(line) for line in server.stdout], daemon=True).start()

    def send(message):
        server.stdin.write(json.dumps(message).encode() + b"\n")
        server.stdin.flush()

    def request(number, method, params):
        send({"id": number, "method": method, "params": params})
        while True:
            reply = json.loads(lines.get(timeout=processes.left()))
            if reply.get("id") == number:
                return reply["result"]

    request(1, "initialize", {"clientInfo": {"name": "live-check", "version": "1"},
                              "capabilities": {"experimentalApi": True}})
    send({"method": "initialized"})
    listing = {"cwds": [str(processes.cwd)]}
    hooks = request(2, "hooks/list", listing)["data"][0]["hooks"]
    trusted = {hook["key"]: {"trusted_hash": hook["currentHash"]} for hook in hooks}
    request(3, "config/batchWrite", {"reloadUserConfig": True, "edits": [
        {"keyPath": "hooks.state", "value": trusted, "mergeStrategy": "upsert"}]})
    states = [hook["trustStatus"] for hook in request(4, "hooks/list", listing)["data"][0]["hooks"]]
    server.stdin.close()
    if set(states) != {"trusted"}:
        raise RuntimeError(f"Codex did not trust the hook: {states}")


def arguments(host, model, port, debug):
    """The CLI arguments of one conversation with the local model."""
    if host == "claude":
        return ["-p", "run the scripted checks", "--model", model, "--permission-mode", "bypassPermissions",
                "--debug-file", debug]
    provider = (f'{{name="mock",base_url="http://127.0.0.1:{port}/v1",env_key="MOCK_KEY",wire_api="responses",'
                'supports_websockets=false,request_max_retries=0,stream_max_retries=0}')
    options = ['model_provider="mock"', f'model="{model}"', "model_providers.mock=" + provider,
               "check_for_update_on_startup=false", "analytics.enabled=false", "feedback.enabled=false",
               'web_search="disabled"', "features.plugins=false", "features.apps=false"]
    return ["exec", "--skip-git-repo-check", "--dangerously-bypass-approvals-and-sandbox",
            *(part for option in options for part in ("-c", option)), "run the scripted checks"]


def judge(reply, deny):
    blocked, ran = MARKER in reply, ("ran-42" if deny else "plain-42") in reply
    return (blocked, ran) == (deny, not deny), blocked, ran


def live(host, cli, model, limit, base):
    env, _ = private_environment(base)
    cwd = base / "workspace"
    cwd.mkdir()
    calls = [("shell", *c) for c in (POWERSHELL if WINDOWS else BASH)]
    if host == "claude":
        calls = [("Bash", *c) for c in BASH] + ([("PowerShell", *c) for c in POWERSHELL] if WINDOWS else [])
    server = serve(host, [(name, command) for name, command, _ in calls])
    port = server.server_port
    env.update(HTTP_PROXY="http://127.0.0.1:9", HTTPS_PROXY="http://127.0.0.1:9", NO_PROXY="127.0.0.1,localhost",
               PYTHONDONTWRITEBYTECODE="1", MOCK_KEY="dummy", ANTHROPIC_API_KEY="dummy",
               ANTHROPIC_BASE_URL=f"http://127.0.0.1:{port}", CLAUDE_CODE_USE_POWERSHELL_TOOL="1",
               CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC="1", DISABLE_AUTOUPDATER="1")
    processes = Processes(env, cwd, limit)
    try:
        print("CLI version:", processes.run([cli, "--version"])[1], flush=True)
        code, output = processes.run([sys.executable, "-I", "-X", "utf8", "-B", REPO / "install.py",
                                      "install", "--host", host])
        if code:
            raise RuntimeError(f"install: exit {code} {output}")
        if host == "codex":
            trust_codex_hook(cli, processes)
        debug = base / "debug.txt"
        code, output = processes.run([cli, *arguments(host, model, port, debug)])
    finally:
        processes.end()
        server.shutdown()
        server.server_close()
    passed = True
    for index, (name, command, deny) in enumerate(calls):
        reply = server.results.get(f"call_{index}", "")
        ok, blocked, ran = judge(reply, deny)
        passed &= ok
        print(f"{'PASS' if ok else 'FAIL'} {name}: {command}\n     block text reached the model: "
              f"{'yes' if blocked else 'no'}, command ran: {'yes' if ran else 'no'}\n"
              f"     {' '.join(reply[max(0, reply.find(MARKER)):].split())[:160] or 'no result'}")
    if not passed:
        print(f"CLI exit {code}: {output[-600:]}")
        if debug.is_file():
            # On a slow PC the host may stop waiting for the hook and let the command run.
            print(*re.findall(r"Slow PreToolUse hooks.*", debug.read_text("utf-8", "replace")), sep="\n")
    return passed


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--host", required=True, choices=MODELS)
    parser.add_argument("--cli", type=Path, help="CLI binary (default: newest VS Code extension, then PATH)")
    parser.add_argument("--model", help="model name that the CLI should believe it talks to")
    parser.add_argument("--limit", type=float, default=300, help="overall limit in seconds (default 300)")
    args = parser.parse_args()
    if not args.limit > 0:
        parser.error("--limit must be positive")
    sys.stdout.reconfigure(errors="backslashreplace")
    cli = args.cli.absolute() if args.cli else find_cli(args.host)
    if not cli or not cli.is_file():
        print(f"No {args.host} CLI found. Install it or name the binary with --cli. Nothing was checked.",
              file=sys.stderr)
        return NO_CLI
    passed = False
    with TemporaryDirectory(prefix="hook-live-", ignore_cleanup_errors=True) as tmp:
        try:
            passed = live(args.host, cli, args.model or MODELS[args.host], args.limit, Path(tmp).resolve())
        except (subprocess.TimeoutExpired, queue.Empty):  # the app-server ended or the time is up
            print(f"No answer within the overall limit of {args.limit:g} seconds.")
        except (OSError, RuntimeError, ValueError, KeyError) as exc:
            print(f"{type(exc).__name__}: {exc}")
    if Path(tmp).exists():
        print("Temporary files remain:", tmp)
    print("PASS" if passed else "FAIL", args.host)
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
