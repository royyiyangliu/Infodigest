#!/usr/bin/env python3
"""
手动验证脚本（不属于每日流程）：直接调用 pipeline.recover_download_failed()，
走真实的回退代码路径（下载 -> DashScope 临时存储 -> 提交 -> 轮询），
只打印规模信息，不写任何仓库文件。

环境变量：DASHSCOPE_API_KEY、AUDIO_URL、LANG_HINT（默认 en）
"""
import os, sys, time
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

import pipeline  # noqa: E402  (读取 DASHSCOPE_API_KEY)

audio_url = os.environ["AUDIO_URL"]
lang = os.environ.get("LANG_HINT", "en")

t0 = time.time()
print(f"调用 recover_download_failed(lang={lang}) ...", flush=True)
result = pipeline.recover_download_failed(audio_url, lang, tag="probe")
res = (result["output"].get("results") or [{}])[0]
print(f"subtask_status={res.get('subtask_status')}  usage={result.get('usage')}")
transcript = pipeline.extract_transcript(result)
print(f"转写行数 {transcript.count(chr(10)) + 1}；字符数 {len(transcript):,}；总用时 {time.time()-t0:.0f}s")
print("开头预览：", transcript[:150].replace("\n", " "))
if len(transcript) < 1000:
    print("[失败] 转写内容过短")
    sys.exit(1)
print("\n[成功] 真实回退路径 recover_download_failed() 可用")
