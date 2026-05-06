# 数字人系统部署与使用说明（前后端）

## 1. 系统概述

本项目包含：

- Android 客户端（`Duix-Mobile/duix-android/dh_aigc_android/test`）
- Python 后端（`backend/main.py`）
- 资源服务（用于模型与基础资源下载）

核心链路：

1. 用户在 Android 端输入文本或语音
2. 语音输入走本地录音后上传后端 `/asr`
3. 后端 `/chat` 调用大模型生成回复
4. 后端 `/speak` 做 TTS 生成音频 URL，并回调设备本地控制服务
5. Android 本地控制服务下载音频并驱动数字人播放与口型联动

---

## 2. 软硬件配置要求

## 2.1 后端主机要求

- 操作系统：Windows 10/11（当前项目在 Windows 环境验证）
- Python：3.10+（建议 3.10/3.11）
- 网络：与真机在同一局域网
- 必装组件：
  - `ffmpeg`（用于音频转码，尤其 `TTS_AUDIO_FORMAT=wav` 和 ASR 预处理）
- 端口：
  - `8000` 后端 API
  - `8001` 资源服务（可选，但模型下载通常需要）
- 防火墙：放通 `8000/8001`

## 2.2 Android 真机要求

- Android 8.0+
- 能访问后端主机局域网 IP
- 首次安装 APK 时允许“安装未知来源应用”（若非 Android Studio 安装）
- 建议网络稳定（Wi-Fi）

## 2.3 开发工具（仅开发/调试时）

- Android Studio（首次安装/调试 App 需要）
- ADB（可选，调试时使用）

---

## 3. 大模型与语音接口说明

## 3.1 LLM（聊天）

- 接口：`POST /chat`
- 作用：将用户问题发送给大模型，返回文本回复
- 当前后端模型变量：
  - `QWEN_MODEL`（默认 `qwen-turbo`）
- SDK：OpenAI 兼容客户端（DashScope Base URL）

## 3.2 TTS（文本转语音）

- 接口：`POST /speak` / `POST /tts`
- 作用：
  - `/tts`：只生成语音文件 URL
  - `/speak`：生成语音并回调数字人设备播放
- 当前实现：
  - `edge-tts` 先生成 mp3，`TTS_AUDIO_FORMAT=wav`，再通过 ffmpeg 转为 wav
  - 最终通过 `BACKEND_PUBLIC_BASE_URL/static/...` 提供下载

## 3.3 ASR（语音转文本）

- 接口：`POST /asr`（上传录音文件）
- 作用：将用户录音识别为文本
- 当前实现：
  - 后端先将音频规范化（必要时转 16k wav）
  - 调用 DashScope ASR（`Recognition`）

---

## 4. 环境变量说明（backend/.env）

关键项：

- `DASHSCOPE_API_KEY`：大模型与 ASR 鉴权
- `DASHSCOPE_BASE_URL`：OpenAI 兼容地址
- `QWEN_MODEL`：聊天模型名
- `EDGE_TTS_VOICE`：TTS 音色
- `TTS_AUDIO_FORMAT`：`wav`
- `BACKEND_PUBLIC_BASE_URL`：真机可访问的后端公网/局域网地址（必须可达）
- `AVATAR_MODE=local`
- `LOCAL_AVATAR_STREAM_URL`
- `LOCAL_AVATAR_PLAYER_TYPE`
- `LOCAL_AVATAR_CONTROL_URL`（有 device 注册时可被按设备回调覆盖）

示例：

```ini
QWEN_MODEL=qwen-turbo
EDGE_TTS_VOICE=zh-CN-XiaoxiaoNeural
TTS_AUDIO_FORMAT=wav
AVATAR_MODE=local
BACKEND_PUBLIC_BASE_URL=http://10.242.12.219:8000
```

---

## 5. 依赖安装

## 5.1 后端依赖

文件：`backend/requirements.txt`

安装：

```powershell
cd e:\jh\digital_human\backend
..\venv\Scripts\pip install -r requirements.txt
```

## 5.2 ffmpeg 安装

- Windows 可用 `choco install ffmpeg` 或手动安装并加入 PATH
- 验证：

```powershell
ffmpeg -version
```

---

## 6. 启动步骤

## 6.1 启动资源服务（作用与资源来源）

资源服务的作用：

- 给 Android 客户端提供可访问的模型与基础资源下载地址（HTTP）
- 避免直接从公网下载导致速度慢或失败
- 在局域网内统一分发资源文件，提升首次安装成功率

资源可从以下来源获取：

- 官方 GitHub Release（推荐作为原始来源）
- 你本地已缓存目录：`e:\jh\digital_human\duix_assets`

常用资源文件示例：

- `gj_dh_res.zip`（基础资源）
- `Sofia.zip`（模型资源）

```powershell
cd e:\jh\digital_human\duix_assets
python -m http.server 8001
```

## 6.2 启动后端

```powershell
cd e:\jh\digital_human\backend
..\venv\Scripts\uvicorn main:app --host 0.0.0.0 --port 8000 --reload
```

## 6.3 Android 端配置与运行

1. 首次安装 App（Android Studio Run 或 APK 安装）
   - 你当前提供的 APK 路径：`e:\jh\digital_human\keystore\release`
   - 若该文件实际为 keystore（非 .apk），请使用 Android Studio 打包输出目录中的 APK 文件进行安装
2. 进入主页面配置：
   - BaseConfig Url
   - Model Url
   - Backend Url：`http://<后端主机局域网IP>:8000`
3. 点击播放进入 CallActivity

---

## 7. 使用说明

## 7.1 文本对话

- 输入问题 -> 发送
- 后端 `/chat` 返回回复
- 后端 `/speak` 触发数字人播报

## 7.2 语音输入

- 长按“按住说话”开始录音
- 松开结束录音并上传 `/asr`
- 识别文本自动发送

---

## 8. 常见问题排查

- 真机无法连接后端：
  - 后端是否 `--host 0.0.0.0`
  - Backend Url 是否填主机 LAN IP
  - 防火墙是否放行 8000
- `语音触发失败：timeout`：
  - 网络抖动或后端处理耗时较长，建议查看后端日志与缩短回复文本
- ASR `DECODE_ERROR`：
  - 录音过短或格式异常，建议说完整句后松开
- release 打包 R8 缺类：
  - 将 `missing_rules.txt` 中规则合并到 `proguard-rules.pro`

---

## 9. 运行与分发建议

- 开发调试：Android Studio 直接 Run `test`
- 日常使用：App 首次安装后可不再依赖 Android Studio
- 多真机分发：推荐导出 APK 后通过网盘/局域网分发安装
