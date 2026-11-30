"""覆盖率门槛：核心模块逐文件检查，任一低于阈值即失败（供 CI 调用）。

用法：
    python backend/tests/coverage_gate.py coverage.json
"""
import json
import sys

THRESHOLD = 70.0

CORE_MODULES = {
    "app/services/verify_rules.py": THRESHOLD,
    "app/services/position_sizing.py": THRESHOLD,
    "app/services/performance_quality.py": THRESHOLD,
    "app/services/db_store.py": THRESHOLD,
    "app/core/sqlite_migrations.py": THRESHOLD,
}


def main(path: str) -> int:
    with open(path, encoding="utf-8") as f:
        report = json.load(f)
    files = {key.replace("\\", "/"): value for key, value in report.get("files", {}).items()}

    failed = []
    for suffix, need in CORE_MODULES.items():
        matches = [value for key, value in files.items() if key.endswith(suffix)]
        if not matches:
            print(f"[MISS] {suffix}: 未出现在覆盖率报告中")
            failed.append(suffix)
            continue
        pct = matches[0]["summary"]["percent_covered"]
        state = "OK" if pct >= need else "FAIL"
        print(f"[{state}] {suffix}: {pct:.1f}%（门槛 {need:.0f}%）")
        if pct < need:
            failed.append(suffix)

    if failed:
        print(f"\n覆盖率门槛未通过：{', '.join(failed)}")
        return 1
    print("\n覆盖率门槛全部通过")
    return 0


if __name__ == "__main__":
    if len(sys.argv) != 2:
        print("用法：python backend/tests/coverage_gate.py coverage.json")
        sys.exit(2)
    sys.exit(main(sys.argv[1]))
