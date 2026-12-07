# -*- coding: utf-8 -*-
# @Time    : 2026-12-07 09:36:29
# @Author  : yangyuexiong
# @File    : check_app_imports.py

"""检查业务目录结构、应用内私有导入与延迟导入说明。"""

import ast
from pathlib import Path

APP_ROOT = Path(__file__).resolve().parents[1] / "app"
SHARED_ROOT_FILES = {
    "models": {"__init__.py", "base.py"},
    "schemas": {"__init__.py", "common.py", "pagination.py", "runtime_limits.py"},
    "services": {"__init__.py"},
}


def check_imports(path: Path) -> list[str]:
    """检查原始导入名称，本模块定义的私有别名由调用者自由命名。"""
    source = path.read_text(encoding="utf-8")
    lines = source.splitlines()
    module = ast.parse(source, filename=str(path))
    errors = []
    for node in ast.walk(module):
        if not isinstance(node, (ast.ImportFrom, ast.Import)):
            continue
        for imported in node.names:
            if isinstance(node, ast.ImportFrom) and node.module != "__future__" and imported.name.startswith("_"):
                errors.append(f"{node.lineno} 不得从其他模块导入私有名称 {imported.name}")
        if isinstance(node, ast.ImportFrom):
            internal = bool(node.level or node.module == "app" or (node.module or "").startswith("app."))
        else:
            internal = any(imported.name.partition(".")[0] == "app" for imported in node.names)
        if internal and node not in module.body and (
            node.lineno < 2 or not lines[node.lineno - 2].strip().startswith("# 延迟导入：")
        ):
            errors.append(f"{node.lineno} 应在内部延迟导入的上一行注明原因")
    return errors


def main() -> None:
    """输出按路径排序的违规位置，有违规时让 CI 失败。"""
    errors = [
        f"app/{path.relative_to(APP_ROOT)}: 业务文件须放在所属领域的 Python 包内"
        for directory, shared_files in SHARED_ROOT_FILES.items()
        for path in sorted((APP_ROOT / directory).glob("*.py"))
        if path.name not in shared_files
    ]
    errors.extend(
        f"app/{path.relative_to(APP_ROOT)}:{error}"
        for path in sorted(APP_ROOT.rglob("*.py"))
        for error in check_imports(path)
    )
    for error in errors:
        print(error)
    if errors:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
