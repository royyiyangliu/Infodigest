#!/usr/bin/env python3
"""
临时测试脚本（不属于每日流程）：验证能否用「DashScope 临时文件存储」替代 litterbox。

流程：
  1. 取音频真实地址（跟随重定向），HEAD 看大小
  2. 向 DashScope 申请上传凭证（GET /api/v1/uploads?action=getPolicy&model=fun-asr），
     打印 max_file_size_mb 等非敏感字段，并与音频大小比较
  3. 下载音频（可选：用 ffmpeg 压成单声道低码率）
  4. 用凭证 POST 到 OSS，得到 oss://... 临时链接（48 小时有效）
  5. 把 oss:// 链接提交给 fun-asr（加请求头 X-DashScope-OssResourceResolve: enable），轮询结果
  6. 只打印字符数与开头少量文字；不写任何仓库文件

环境变量：DASHSCOPE_API_KEY（必需）；AUDIO_URL（必需）；COMPRESS=1（可选，先压缩再上传）
安全：不打印 policy / signature / API Key。
"""
import os, sys, time, json, subprocess, tempfile
import requests

API_KEY = os.environ.get("DASHSCOPE_API_KEY", "")
AUDIO_URL = os.environ.get("AUDIO_URL", "")
COMPRESS = os.environ.get("COMPRESS", "0") == "1"
MODEL = "fun-asr"
BASE = "https://dashscope.aliyuncs.com/api/v1"
UA = {"User-Agent": "Mozilla/5.0 (compatible; infodigest-test)"}


def step(msg):
    print(f"\n=== {msg} ===", flush=True)


def fail(msg):
    print(f"[失败] {msg}", flush=True)
    sys.exit(1)


def main():
    if not API_KEY or not AUDIO_URL:
        fail("缺少 DASHSCOPE_API_KEY 或 AUDIO_URL")

    # 1) 解析真实地址与大小
    step("1. 解析音频地址")
    r = requests.head(AUDIO_URL, allow_redirects=True, timeout=30, headers=UA)
    final_url = r.url
    size = int(r.headers.get("Content-Length", 0))
    print(f"HTTP {r.status_code}；大小 {size/1048576:.1f} MB；类型 {r.headers.get('Content-Type')}")

    # 2) 申请上传凭证
    step("2. 申请 DashScope 临时上传凭证")
    resp = requests.get(
        f"{BASE}/uploads",
        params={"action": "getPolicy", "model": MODEL},
        headers={"Authorization": f"Bearer {API_KEY}", "Content-Type": "application/json"},
        timeout=30,
    )
    print(f"HTTP {resp.status_code}")
    if not resp.ok:
        fail(f"获取凭证失败：{resp.text[:300]}")
    pol = resp.json().get("data", {})
    safe = {k: pol.get(k) for k in ("upload_host", "upload_dir", "expire_in_seconds",
                                    "max_file_size_mb", "capacity_limit_mb",
                                    "x_oss_object_acl", "x_oss_forbid_overwrite")}
    print("凭证（已省略 policy/signature）：", json.dumps(safe, ensure_ascii=False))
    max_mb = pol.get("max_file_size_mb")
    if max_mb and size and size / 1048576 > float(max_mb) and not COMPRESS:
        fail(f"音频 {size/1048576:.1f} MB 超过该模型临时上传上限 {max_mb} MB；"
             f"可用 COMPRESS=1 压缩后重试。")

    # 3) 下载（可选压缩）
    step("3. 下载音频")
    tmpdir = tempfile.mkdtemp()
    src = os.path.join(tmpdir, "src.mp3")
    t0 = time.time()
    with requests.get(final_url, stream=True, timeout=120, headers=UA) as g:
        g.raise_for_status()
        with open(src, "wb") as f:
            for chunk in g.iter_content(1 << 16):
                f.write(chunk)
    print(f"已下载 {os.path.getsize(src)/1048576:.1f} MB，用时 {time.time()-t0:.0f}s")
    upload_path = src
    if COMPRESS:
        step("3b. ffmpeg 压缩为单声道 32kbps")
        dst = os.path.join(tmpdir, "small.mp3")
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", src, "-ac", "1",
                        "-b:a", "32k", dst], check=True)
        upload_path = dst
        print(f"压缩后 {os.path.getsize(dst)/1048576:.1f} MB")

    # 4) 上传到 OSS
    step("4. 上传到 DashScope 临时存储")
    fname = os.path.basename(upload_path)
    key = f"{pol['upload_dir']}/{fname}"
    t0 = time.time()
    with open(upload_path, "rb") as f:
        up = requests.post(
            pol["upload_host"],
            data={
                "OSSAccessKeyId": pol["oss_access_key_id"],
                "Signature": pol["signature"],
                "policy": pol["policy"],
                "key": key,
                "x-oss-object-acl": pol.get("x_oss_object_acl", "private"),
                "x-oss-forbid-overwrite": str(pol.get("x_oss_forbid_overwrite", "true")).lower(),
                "success_action_status": "200",
            },
            files={"file": (fname, f, "audio/mpeg")},   # file 必须是最后一个表单域
            timeout=900,
        )
    print(f"OSS 上传 HTTP {up.status_code}，用时 {time.time()-t0:.0f}s")
    if up.status_code != 200:
        fail(f"上传失败：{up.text[:400]}")
    oss_url = "oss://" + key
    print("临时链接已生成（oss:// 前缀，48 小时有效）")

    # 5) 提交 fun-asr
    step("5. 提交 Fun-ASR 转写（oss:// 链接）")
    hdr = {
        "Authorization": f"Bearer {API_KEY}",
        "Content-Type": "application/json",
        "X-DashScope-Async": "enable",
        "X-DashScope-OssResourceResolve": "enable",
    }
    payload = {
        "model": MODEL,
        "input": {"file_urls": [oss_url]},
        "parameters": {"diarization_enabled": True, "language_hints": ["en"]},
    }
    sub = requests.post(f"{BASE}/services/audio/asr/transcription", headers=hdr,
                        json=payload, timeout=30)
    print(f"提交 HTTP {sub.status_code}")
    if not sub.ok:
        fail(f"提交失败：{sub.text[:400]}")
    task_id = sub.json()["output"]["task_id"]
    print("task_id:", task_id)

    deadline = time.time() + 3600
    data = None
    while time.time() < deadline:
        p = requests.get(f"{BASE}/tasks/{task_id}",
                         headers={"Authorization": f"Bearer {API_KEY}"}, timeout=30)
        p.raise_for_status()
        data = p.json()
        st = data["output"]["task_status"]
        print(f"[asr] task_status={st}", flush=True)
        if st in ("SUCCEEDED", "FAILED", "CANCELLED"):
            break
        time.sleep(15)
    else:
        fail("等待超过 3600s")

    out = data["output"]
    res = (out.get("results") or [{}])[0]
    print(f"子任务状态 subtask_status={res.get('subtask_status')} "
          f"code={res.get('code') or out.get('code')} message={res.get('message') or out.get('message')}")
    print("usage:", json.dumps(data.get("usage"), ensure_ascii=False))
    if res.get("subtask_status") != "SUCCEEDED" or not res.get("transcription_url"):
        fail("转写未成功，见上面的 code / message")

    # 6) 只看规模，不落盘
    step("6. 校验转写结果")
    tr = json.loads(requests.get(res["transcription_url"], timeout=60).content)
    sents = [s for t in tr.get("transcripts", []) for s in t.get("sentences", [])]
    text = " ".join(s.get("text", "").strip() for s in sents)
    print(f"句子数 {len(sents)}；字符数 {len(text):,}")
    print("开头预览：", text[:150])
    print("\n[成功] DashScope 临时存储 + oss:// 链接 + fun-asr 转写 全链路可用")


if __name__ == "__main__":
    main()
