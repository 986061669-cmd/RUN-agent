# -*- coding: utf-8 -*-
"""把本地项目同步到远程服务器（SFTP 上传 + 装依赖 + 自检）。

服务器地址与凭据从环境变量读，避免把密码写进仓库：

    export DEPLOY_HOST=1.2.3.4
    export DEPLOY_USER=root
    export DEPLOY_PASSWORD=******
    python deploy.py
"""
import os
import sys

import paramiko

# 某些环境（受限沙箱 / 深调用栈）里 paramiko 建立加密通道时会撞到默认递归上限，
# 报一个和 SSH 完全无关的 RecursionError；这里先放宽。
sys.setrecursionlimit(30000)

HOST = os.environ.get("DEPLOY_HOST", "")
USER = os.environ.get("DEPLOY_USER", "root")
PASSWORD = os.environ.get("DEPLOY_PASSWORD", "")
REMOTE_DIR = os.environ.get("DEPLOY_DIR", "/root/agent")
LOCAL_DIR = os.path.dirname(os.path.abspath(__file__))

SKIP = {"__pycache__", ".git", "deploy.py"}


def main():
    if not HOST or not PASSWORD:
        print("请先设置环境变量 DEPLOY_HOST / DEPLOY_USER / DEPLOY_PASSWORD")
        return 1

    client = paramiko.SSHClient()
    client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    print(f"连接 {HOST} ...")
    client.connect(HOST, port=22, username=USER, password=PASSWORD, timeout=20,
                   look_for_keys=False, allow_agent=False)

    sftp = client.open_sftp()

    def mkdir_p(path):
        try:
            sftp.stat(path)
        except IOError:
            mkdir_p(os.path.dirname(path))
            sftp.mkdir(path)

    mkdir_p(REMOTE_DIR)

    count = 0
    for root, dirs, files in os.walk(LOCAL_DIR):
        dirs[:] = [d for d in dirs if d not in SKIP]
        rel = os.path.relpath(root, LOCAL_DIR)
        remote_root = REMOTE_DIR if rel == "." else f"{REMOTE_DIR}/{rel.replace(os.sep, '/')}"
        if rel != ".":
            mkdir_p(remote_root)
        for f in files:
            if f in SKIP or f.endswith(".pyc") or f.startswith(".env"):
                continue
            local_path = os.path.join(root, f)
            remote_path = f"{remote_root}/{f}"
            sftp.put(local_path, remote_path)
            print(f"  上传 {rel}/{f}" if rel != "." else f"  上传 {f}")
            count += 1
    sftp.close()
    print(f"共上传 {count} 个文件")

    print("安装依赖（可能需要一分钟）...")
    stdin, stdout, stderr = client.exec_command(
        f"cd {REMOTE_DIR} && python3 -m pip install --quiet -r requirements.txt",
        timeout=180,
    )
    stdout.read()
    err = stderr.read().decode(errors="replace")
    if err.strip():
        print("pip 输出:", err[-500:])

    stdin, stdout, stderr = client.exec_command(
        f"cd {REMOTE_DIR} && python3 -c 'from core.config import MODEL; from tools import TOOLS; "
        f"print(\"model:\", MODEL); print(\"tools:\", [t[\"function\"][\"name\"] for t in TOOLS])'",
        timeout=30,
    )
    print("验证结果:")
    print(stdout.read().decode(errors="replace"))
    print(stderr.read().decode(errors="replace"))

    client.close()
    print(f"部署完成！项目在服务器 {REMOTE_DIR}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
