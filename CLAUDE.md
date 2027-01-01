# frontier-radar

- 机器人每 3 小时向仓库提交一次 `data/`。推送前先 `git pull --rebase`，不要手改 `data/`。
- Python 依赖在根目录的 `requirements.txt`，README 里写的 `pipeline/` 路径不对。
- 没有自动化测试。改前端后跑一次 `cd web && npm run build`，它包含类型检查。
