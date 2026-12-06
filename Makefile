# 常用动作都收在这里，新人不用读文档猜命令。
.PHONY: help run test e2e check docker clean

help:
	@echo "make run     起服务（默认 http://127.0.0.1:8430/，首次打开是初始化向导）"
	@echo "make test    单元 + 架构测试（不需要 key，不需要起服务）"
	@echo "make e2e     端到端冒烟（真起服务、真发请求）"
	@echo "make check   test + e2e + JS 语法检查"
	@echo "make docker 构建镜像"
	@echo "make clean   删掉本地运行产物与缓存"

run:
	./start.sh

test:
	python3 -m unittest discover -s tests -v

e2e:
	python3 scripts/e2e.py

check: test e2e
	@for f in web/app.js web/sw.js web/lib/*.js web/views/*.js web/views/admin/*.js; do node --check "$$f" || exit 1; done
	@echo "JS 语法检查通过"

docker:
	docker build -t jieban:latest .

clean:
	rm -f data/*.db
	find . -name __pycache__ -type d -prune -exec rm -rf {} +
	rm -rf .pytest_cache

package:
	python3 scripts/package_submission.py $(if $(VOICE),--with-voice,)

llm-check:
	python3 scripts/check_llm.py
