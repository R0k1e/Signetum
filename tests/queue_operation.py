"""Run one Signetum operation in its own process with the fixture's native tools."""

import sys
from importlib import import_module
from pathlib import Path

from native_tools import patch_native_tools
from signetum import runtime_identity


def main() -> int:
    root, module, *arguments = sys.argv[1:]
    patch_native_tools(Path(root), setattr)
    # Model the installed source, as the consumer_engine fixture does in process.
    setattr(runtime_identity, "engine_source", lambda repository: "skill")  # noqa: B010
    operation = import_module("signetum." + module)
    return operation.queue_main(arguments) if module == "lifecycle" else operation.main(arguments)


if __name__ == "__main__":
    raise SystemExit(main())
