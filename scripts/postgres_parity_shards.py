from collections import Counter, defaultdict

import pytest


def pytest_addoption(parser):
    group = parser.getgroup("postgres-parity")
    group.addoption("--parity-shards", type=int, required=True, help="Total parity shards")
    group.addoption(
        "--parity-shard", type=int, help="One-based shard index; omit to verify coverage"
    )


def partition_by_file(items, count):
    by_file = defaultdict(list)
    for item in items:
        by_file[item.path].append(item)
    if not 1 <= count <= len(by_file):
        raise pytest.UsageError(f"Cannot make {count} nonempty shards from {len(by_file)} files")

    shards = [[] for _ in range(count)]
    # Each test recreates the database schema, so collected test count is the
    # baseline cost estimate. Place larger files first to minimize imbalance.
    for path in sorted(by_file, key=lambda path: (-len(by_file[path]), path)):
        lightest = min(shards, key=len)
        lightest.extend(by_file[path])

    full = Counter(item.nodeid for item in items)
    partitioned = Counter(item.nodeid for shard in shards for item in shard)
    if full != partitioned or len(full) != len(items):
        raise pytest.UsageError("PostgreSQL shards must cover each collected test exactly once")
    return shards


@pytest.hookimpl(trylast=True)
def pytest_collection_modifyitems(config, items):
    count = config.getoption("--parity-shards")
    index = config.getoption("--parity-shard")
    if index is None and not config.getoption("collectonly"):
        raise pytest.UsageError("Provide --parity-shard to run tests")
    if index is not None and not 1 <= index <= count:
        raise pytest.UsageError(f"--parity-shard must be between 1 and {count}")

    shards = partition_by_file(items, count)
    reporter = config.pluginmanager.get_plugin("terminalreporter")
    if reporter is not None:
        sizes = ", ".join(str(len(shard)) for shard in shards)
        reporter.write_line(f"PostgreSQL shard coverage: {len(items)} unique tests ({sizes})")
    if index is not None:
        selected = {item.nodeid for item in shards[index - 1]}
        deselected = [item for item in items if item.nodeid not in selected]
        config.hook.pytest_deselected(items=deselected)
        items[:] = [item for item in items if item.nodeid in selected]
