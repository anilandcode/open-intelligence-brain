import json
from collections.abc import Callable
from time import monotonic
from typing import Any, Protocol

import quickjs


class CodeError(Exception):
    pass


def remaining(deadline: float) -> float:
    seconds = deadline - monotonic()
    if seconds <= 0:
        raise CodeError("Code execution timed out")
    return seconds


class CodeSandbox(Protocol):
    def run(
        self, code: str, dispatch: Callable[[str, list], Any], *, deadline: float, memory_mb: int
    ) -> Any: ...


# Poll from Python between JS jobs: QuickJS disables Python callbacks under a CPU limit.
# The dispatcher and request queue stay in this closure, not on the global object.
_BOOTSTRAP = r"""
(() => {
    const {parse, stringify} = JSON;
    const {freeze} = Object;
    const AsyncFunction = (async () => {}).constructor;
    const compile = Function;
    const errorType = Error;
    const errors = new WeakMap();
    const recordError = errors.set.bind(errors);
    const readError = errors.get.bind(errors);
    const jobs = {__proto__: null};
    let head = 0, tail = 0, result;
    const send = (method, args) => new Promise((resolve, reject) => {
        jobs[tail++] = {method, args: stringify(args), resolve, reject};
    });
    const brain = freeze({
        tools: freeze({
            find: (filters = {}) => send("tools.find", [filters]),
            schema: name => send("tools.schema", [name]),
            call: (name, connection, args) => send("tools.call", [name, connection, args]),
        }),
        knowledge: freeze({
            search: (query, limit = 10) => send("knowledge.search", [query, limit]),
            get: id => send("knowledge.get", [id]),
        }),
        sources: freeze({
            search: (query, limit = 10) => send("sources.search", [query, limit]),
        }),
    });
    function start(source) {
        let body;
        try {
            body = compile("brain", '"use strict"; return (\n' + source + '\n);');
        } catch {
            body = new AsyncFunction("brain", '"use strict";\n' + source);
        }
        return body(brain);
    }
    return (op, payload) => {
        if (op === "start") {
            (async () => {
                try {
                    let value = start(parse(payload));
                    if (typeof value === "function") value = value();
                    result = stringify(await value) ?? "null";
                } catch (error) {
                    result = "!" + (readError(error) ?? "JavaScript failed or returned a non-JSON value");
                }
            })();
        } else if (op === "result") {
            return result;
        } else if (op === "request") {
            return jobs[head]?.method;
        } else if (op === "arguments") {
            return jobs[head].args;
        } else {
            const job = jobs[head];
            delete jobs[head++];
            const response = parse(payload);
            if (op === "ok") job.resolve(response);
            else {
                const error = new errorType(response);
                recordError(error, response);
                job.reject(error);
            }
        }
    };
})()
"""


class QuickJSSandbox:
    def run(
        self, code: str, dispatch: Callable[[str, list], Any], *, deadline: float, memory_mb: int
    ) -> Any:
        ctx = quickjs.Context()
        ctx.set_memory_limit(memory_mb * 1024 * 1024)

        def bounded(fn, *args):
            ctx.set_time_limit(remaining(deadline))
            return fn(*args)

        try:
            control = bounded(ctx.eval, _BOOTSTRAP)
            # Passing JS source as a JSON literal also preserves embedded NUL characters.
            bounded(control, "start", json.dumps(code))
            while True:
                result = bounded(control, "result", "")
                if result is not None:
                    if result.startswith("!"):
                        raise CodeError(result[1:])
                    value = json.loads(result)
                    json.dumps(value, ensure_ascii=False).encode()
                    return value
                if bounded(ctx.execute_pending_job):
                    continue
                method = bounded(control, "request", "")
                if method is None:
                    raise CodeError("JavaScript did not settle")
                remaining(deadline)
                try:
                    encoded = bounded(control, "arguments", "")
                    args = json.loads(encoded) if encoded is not None else None
                    if not isinstance(args, list):
                        raise CodeError("Invalid bridge arguments")
                    reply = json.dumps(dispatch(method, args), allow_nan=False)
                except CodeError as exc:
                    bounded(control, "error", json.dumps(str(exc)))
                else:
                    bounded(control, "ok", reply)
        except (RecursionError, ValueError) as exc:
            raise CodeError("Invalid or excessively nested JSON") from exc
        except quickjs.JSException as exc:
            if str(exc).startswith("InternalError: interrupted"):
                raise CodeError("Code execution timed out") from None
            raise CodeError("JavaScript failed or exceeded the sandbox memory limit") from None
