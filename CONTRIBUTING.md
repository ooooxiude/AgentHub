# Contributing

当前功能冻结；优先文档、真实缺陷修复和复现，不引入新业务功能。保持 Python Host / Pi RPC 架构。修改时说明目的、影响范围、验证命令和限制；保留第三方来源说明。建议 Conventional Commits。

提交前运行 `python -m unittest discover -s tests -p "test_*.py" -v`，暂存后运行 `python scripts/check_publish.py`。真实模型脚本单独授权运行，不纳入普通回归；禁止提交 .env、WorkDatabase、认证文件或真实日志。公开分发仍须核实上游许可。
