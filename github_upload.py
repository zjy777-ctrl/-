#!/usr/bin/env python3
"""通过 GitHub REST API 上传本仓库（适用于 github.com 被网络阻断、但 api.github.com 可用的环境）。

用法：
    set GITHUB_TOKEN=github_pat_xxx          # 不要把 token 写进命令行历史或代码
    python tools/github_upload.py --repo football-yueqiu --private

可选：
    --owner <用户名或组织>   默认使用 token 所属账号
    --branch main            目标分支，默认 main
    --description "..."      仓库简介
    --topics a,b,c           仓库标签
    --dry-run                只检查 token 与文件清单，不上传
    --message "..."          提交信息

依赖：Python 3.9+ 标准库；git（用于读取已跟踪文件清单，脚本会自动查找 PATH 或 ../toolchain/git）。
"""
import argparse
import base64
import glob
import json
import os
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request

API = "https://api.github.com"
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def find_git():
    for candidate in ("git", os.path.join(ROOT, "toolchain", "git", "cmd", "git.exe"),
                      os.path.join(ROOT, "toolchain", "git", "bin", "git.exe")):
        try:
            subprocess.run([candidate, "--version"], capture_output=True, check=True)
            return candidate
        except (OSError, subprocess.CalledProcessError):
            continue
    sys.exit("未找到 git，可安装 Git 或把 MinGit 放到 toolchain/git")


def git_files(git):
    """返回 [(path, mode, bytes)]，来自 git 索引，等价于将要提交的内容。"""
    out = subprocess.run([git, "-c", "core.quotepath=false", "-C", ROOT, "ls-files", "-s"],
                         capture_output=True, text=True, encoding="utf-8", check=True).stdout
    files = []
    for line in out.splitlines():
        if not line.strip():
            continue
        meta, path = line.split("\t", 1)
        mode, _sha, _stage = meta.split()
        full = os.path.join(ROOT, path)
        with open(full, "rb") as f:
            files.append((path, mode, f.read()))
    return files


def request(method, path, token, payload=None, ok=(200, 201, 204)):
    url = path if path.startswith("https://") else API + path
    data = None if payload is None else json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("Authorization", "Bearer " + token)
    req.add_header("Accept", "application/vnd.github+json")
    req.add_header("X-GitHub-Api-Version", "2022-11-28")
    req.add_header("User-Agent", "yueqiu-uploader")
    if data is not None:
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            body = resp.read().decode("utf-8")
            return resp.status, (json.loads(body) if body else {})
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", "replace")
        try:
            parsed = json.loads(body)
        except ValueError:
            parsed = {"message": body[:300]}
        return e.code, parsed


def die(status, payload, action):
    msg = payload.get("message", "") if isinstance(payload, dict) else ""
    hint = ""
    if status == 401:
        hint = "token 无效或已过期"
    elif status == 403:
        hint = "权限不足或触发限流：classic PAT 需要 repo 权限；fine-grained 需要 Contents 读写 + Administration 读写（创建仓库时）"
    elif status == 404:
        hint = "资源不存在（仓库/分支/组织名是否正确？）"
    elif status == 422:
        hint = "请求被拒绝（仓库可能已存在同名、或分支已受保护）"
    sys.exit(f"[失败] {action}: HTTP {status} {msg} {hint}")


def upload_asset(upload_url, name, data, content_type, token):
    """把文件作为 Release 附件上传（uploads.github.com）。"""
    url = upload_url.split("{")[0] + "?name=" + urllib.parse.quote(name)
    req = urllib.request.Request(url, data=data, method="POST")
    req.add_header("Authorization", "Bearer " + token)
    req.add_header("Accept", "application/vnd.github+json")
    req.add_header("Content-Type", content_type)
    req.add_header("User-Agent", "yueqiu-uploader")
    try:
        with urllib.request.urlopen(req, timeout=600) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", "replace")
        try:
            return e.code, json.loads(body)
        except ValueError:
            return e.code, {"message": body[:300]}


RELEASE_ASSETS = [
    ("-内测版.apk", "football-yueqiu-{tag}-debug.apk", "application/vnd.android.package-archive"),
    ("-正式签名版.apk", "football-yueqiu-{tag}-release.apk", "application/vnd.android.package-archive"),
    ("-GooglePlay.aab", "football-yueqiu-{tag}-release.aab", "application/octet-stream"),
]


def find_assets(assets_dir, tag):
    found = []
    for pattern, target, ctype in RELEASE_ASSETS:
        matches = glob.glob(os.path.join(assets_dir, "*" + pattern))
        if matches:
            found.append((matches[0], target.format(tag=tag), ctype))
    return found


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--repo", default="football-yueqiu")
    ap.add_argument("--owner", default="")
    ap.add_argument("--branch", default="main")
    ap.add_argument("--description", default="足球约球 App：同城约球、定位打卡、信誉与互评（需求文档 + 全栈原型 + Android 安装包工程）")
    ap.add_argument("--topics", default="football,sports,social-network,python,capacitor,android,sqlite")
    ap.add_argument("--message", default="chore: 初始化仓库")
    ap.add_argument("--private", action="store_true", default=True)
    ap.add_argument("--public", dest="private", action="store_false")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--release", action="store_true", help="把 APK/AAB 作为 Release 附件上传")
    ap.add_argument("--tag", default="v1.0.2", help="Release 标签，默认 v1.0.2")
    ap.add_argument("--assets-dir", default=os.path.join(ROOT, "deliverables", "安装包"))
    ap.add_argument("--token", default="")
    ap.add_argument("--token-file", default="", help="从文件读取 token（推荐，避免出现在命令行历史）")
    args = ap.parse_args()

    token = args.token
    if args.token_file:
        try:
            with open(args.token_file, encoding="utf-8") as f:
                token = f.read().strip()
        except OSError as e:
            sys.exit(f"读取 token 文件失败：{e}")
    token = token or os.environ.get("GITHUB_TOKEN", "")
    if not token:
        sys.exit("缺少 token：用 --token-file 指定文件，或设置环境变量 GITHUB_TOKEN")

    assets = find_assets(args.assets_dir, args.tag) if args.release else []

    git = find_git()
    files = git_files(git)
    total = sum(len(b) for _, _, b in files)
    largest = max(files, key=lambda f: len(f[2]))
    print(f"[1/6] 待上传 {len(files)} 个文件，合计 {total/1024/1024:.2f} MB，最大 {largest[0]} ({len(largest[2])/1024:.0f} KB)")
    if any(len(b) > 100 * 1024 * 1024 for _, _, b in files):
        sys.exit("存在超过 100MB 的文件，GitHub 会拒绝，请改用 Git LFS 或移出仓库")

    status, me = request("GET", "/user", token, ok=(200,))
    if status != 200:
        die(status, me, "校验 token")
    login = me["login"]
    owner = args.owner or login
    print(f"[2/6] 认证通过：{login}（目标仓库 {owner}/{args.repo}）")

    if args.dry_run:
        if assets:
            print(f"[dry-run] Release {args.tag} 将上传 {len(assets)} 个附件：")
            for local, name, _ in assets:
                print(f"          {os.path.basename(local)} -> {name} ({os.path.getsize(local)/1024/1024:.1f} MB)")
        print("[dry-run] 不再继续上传")
        return

    # 3. 仓库：不存在则创建
    status, repo = request("GET", f"/repos/{owner}/{args.repo}", token, ok=(200,))
    if status == 404:
        print(f"[3/6] 仓库不存在，创建中…")
        payload = {"name": args.repo, "private": args.private, "description": args.description,
                   "auto_init": False, "has_issues": True, "has_wiki": False}
        if owner == login:
            status, repo = request("POST", "/user/repos", token, payload)
        else:
            status, repo = request("POST", f"/orgs/{owner}/repos", token, payload)
        if status not in (200, 201):
            die(status, repo, "创建仓库")
        print(f"       已创建：{repo['html_url']}")
    elif status == 200:
        print(f"[3/6] 仓库已存在：{repo['html_url']}（将在其上创建新提交）")
    else:
        die(status, repo, "查询仓库")

    # topics（失败不阻塞）
    if args.topics:
        request("PUT", f"/repos/{owner}/{args.repo}/topics", token,
                {"names": [t.strip() for t in args.topics.split(",") if t.strip()]}, ok=(200, 201, 403, 404, 422))

    # 4. 分支与父提交
    parent_commit = None
    base_tree = None
    status, ref = request("GET", f"/repos/{owner}/{args.repo}/git/ref/heads/{args.branch}", token, ok=(200, 404))
    if status == 200:
        parent_commit = ref["object"]["sha"]
        status2, commit = request("GET", f"/repos/{owner}/{args.repo}/git/commits/{parent_commit}", token, ok=(200,))
        if status2 == 200:
            base_tree = commit["tree"]["sha"]
        print(f"[4/6] 在已有分支 {args.branch} 上增量提交（父提交 {parent_commit[:8]}）")
    else:
        print(f"[4/6] 分支 {args.branch} 尚不存在，将创建首个提交")

    # 5. 上传 blob
    print(f"[5/6] 上传文件内容（{len(files)} 个 blob）…")
    tree_entries = []
    for idx, (path, mode, content) in enumerate(files, 1):
        status, blob = request("POST", f"/repos/{owner}/{args.repo}/git/blobs", token,
                               {"content": base64.b64encode(content).decode("ascii"), "encoding": "base64"})
        if status not in (200, 201):
            die(status, blob, f"上传 {path}")
        tree_entries.append({"path": path, "mode": mode, "type": "blob", "sha": blob["sha"]})
        if idx % 25 == 0 or idx == len(files):
            print(f"       {idx}/{len(files)}")

    tree_payload = {"tree": tree_entries}
    if base_tree:
        tree_payload["base_tree"] = base_tree
    status, tree = request("POST", f"/repos/{owner}/{args.repo}/git/trees", token, tree_payload)
    if status not in (200, 201):
        die(status, tree, "创建目录树")

    commit_payload = {"message": args.message, "tree": tree["sha"]}
    if parent_commit:
        commit_payload["parents"] = [parent_commit]
    status, commit = request("POST", f"/repos/{owner}/{args.repo}/git/commits", token, commit_payload)
    if status not in (200, 201):
        die(status, commit, "创建提交")

    if parent_commit:
        status, _ = request("PATCH", f"/repos/{owner}/{args.repo}/git/refs/heads/{args.branch}", token,
                            {"sha": commit["sha"], "force": False})
    else:
        status, _ = request("POST", f"/repos/{owner}/{args.repo}/git/refs", token,
                            {"ref": f"refs/heads/{args.branch}", "sha": commit["sha"]})
    if status not in (200, 201):
        die(status, {}, "更新分支指针")

    print(f"[6/6] 完成：{repo['html_url']}  分支 {args.branch}  提交 {commit['sha'][:8]}")

    # 校验：读取远端分支树，确认文件数量
    status, remote_tree = request(
        "GET", f"/repos/{owner}/{args.repo}/git/trees/{args.branch}?recursive=1", token, ok=(200,))
    if status == 200:
        blob_count = len([x for x in remote_tree.get("tree", []) if x.get("type") == "blob"])
        print(f"      远端已跟踪文件：{blob_count} 个（本地 {len(files)} 个）")
        if blob_count != len(files):
            print("      注意：远端文件数与本地不一致，请检查是否被分支保护或规则拦截")

    # 可选：创建 Release 并上传 APK/AAB
    if args.release and assets:
        print(f"[release] 创建 {args.tag} 并上传 {len(assets)} 个附件…")
        status, rel = request("GET", f"/repos/{owner}/{args.repo}/releases/tags/{args.tag}", token, ok=(200, 404))
        if status == 404:
            body = (
                "## 足球约球 " + args.tag + "\n\n"
                "同城约球、定位打卡、信誉与互评的完整原型。\n\n"
                "### 安装\n"
                "1. 安装 `*-debug.apk` 或 `*-release.apk`（Android 6.0+）\n"
                "2. 电脑启动服务：`cd app && python server/main.py 8099`\n"
                "3. App 首次启动填写服务器地址，登录 `13800000001 / 123456`\n\n"
                "> 演示用途，未接入真实短信、实名、支付与内容审核。"
            )
            status, rel = request("POST", f"/repos/{owner}/{args.repo}/releases", token, {
                "tag_name": args.tag, "target_commitish": args.branch, "name": f"足球约球 {args.tag}",
                "body": body, "draft": False, "prerelease": False,
            })
            if status not in (200, 201):
                die(status, rel, "创建 Release")
            print(f"      Release: {rel['html_url']}")
        else:
            print(f"      Release 已存在：{rel['html_url']}")

        existing = {a["name"] for a in rel.get("assets", [])} if status == 200 else set()
        for local, name, ctype in assets:
            if name in existing:
                print(f"      跳过已存在附件：{name}")
                continue
            with open(local, "rb") as f:
                data = f.read()
            st, asset = upload_asset(rel["upload_url"], name, data, ctype, token)
            if st not in (200, 201):
                print(f"      附件上传失败 {name}: HTTP {st} {asset.get('message', '')}")
            else:
                print(f"      已上传 {name} ({len(data)/1024/1024:.1f} MB)")

    print(f"      打开 {repo['html_url']} 查看 README 与 Actions")


if __name__ == "__main__":
    main()
