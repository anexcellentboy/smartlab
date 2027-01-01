# SmartLab · 智能实验教学系统

> **⚠️ 演示项目声明（Demo Disclaimer）**
>
> 本项目仅作为演示（Demo）用途公开，**未针对生产环境进行安全性加固**（包括但不限于认证授权、会话与密钥管理、接口限流、输入校验、依赖漏洞、网络暴露面与部署安全等方面均未按生产标准审计/加固）。
> 本项目按 **“现状”（AS IS）** 提供，不附带任何明示或默示的担保。
> 如需将本项目的全部或部分代码用于真实环境、教学生产系统或对外服务，请自行完成安全评估与加固，并**自行承担由此产生的一切风险与责任**；作者不对任何直接或间接损失承担责任。

> 版本 **v2.3.0** — 一套代码、一个进程、一个数据库文件，浏览器访问即可。

教师电脑启动一个 Flask 服务，全班学生用手机 / 平板 / 电脑连上来做实验：摄像头抽帧上传、服务端调用视觉模型逐点判定、实时字幕回推，同时覆盖实验库、预习推送、课堂看板、实验预约、实验室座位、过程录像、复习与审计等教学全流程。

## 功能概览

- **实时判定**：学生端 10fps 抽帧、只上传单帧；服务端有界队列 + 多线程调用 OpenAI 兼容模型，边生成边推送（`infer.delta`），并带规则库兜底。
- **课堂教学**：实验库与实验编辑、预习推送、实时看板、课堂口令加入、危险操作红线提醒。
- **实验管理**：实验室与座位、实验课预约、教室大屏端（`/classroom`）、实验室公用终端（`/terminal`）。
- **过程与复习**：过程记录、录像回放、复习管理、审计日志。
- **扩展能力**：语音提问、数字人讲解、SciencePal 智能体（均可在系统运维页配置，未配置时自动降级）。
- **单机部署**：Flask + SQLite（WAL）+ 同源托管 React 19 SPA；支持 Windows / macOS / Linux，可一键构建前端。

## 技术栈

| 层 | 技术 |
|---|---|
| 后端 | Python 3.10+、Flask、Peewee（SQLite）、Flask-SocketIO、PyJWT、bcrypt、cryptography |
| 前端 | React 19、TypeScript、Vite、Tailwind CSS、TanStack Query、Zustand、Socket.IO Client |
| 实时 | Socket.IO（不可用时降级 SSE / 轮询） |
| 推理 | 外部 OpenAI 兼容 API（本机 Ollama / LM Studio / vLLM，或云端） |

## 目录结构

```
backend/                Flask 后端（server/api → services → models、推理队列、实时 Hub、启动器）
  server/               业务与接口代码
  tests/                pytest 测试（约 30 个测试文件）
  docs/                 API 调用方法、部署与使用说明、SciencePal 说明
  requirements.txt      Python 依赖
frontend/               React 19 SPA 源码（src/features 按角色划分页面）
scripts/                启动 / 验证 / 压测 / 运维脚本（含 Windows 批处理）
packaging/              打包脚本与用户使用说明
data/                   运行期数据目录（仓库内仅保留空的 *.json 配置占位）
项目架构介绍.md          代码组织与一次请求在系统里的流动
启动与关闭说明.md        安装、启动、关闭、排障
资源使用声明.md          第三方依赖与合规声明
```

## 快速开始

> 本仓库为**脱敏源码**：不含 `.env`、数据库、密钥、日志与录像；`data/*.json` 均为空占位，`frontend/dist` 需自行构建。

### 1. 准备环境

- Python 3.10+
- Node.js 20+ 与 pnpm（构建前端）

```bash
# 后端依赖
cd backend
python3 -m venv .venv
./.venv/bin/pip install -r requirements.txt

# 前端构建
cd ../frontend
pnpm install && pnpm build
```

### 2. 配置

```bash
# 可选：复制配置样例并修改（不配置也能以默认值启动）
cp .env.example backend/.env
```

- 首次启动会自动生成 `data/.env`（随机密钥）与 `data/lab.db`，并在控制台打印初始管理员密码（账号 `admin`，首次登录要求改密）。
- 模型 API 在登录后的「系统运维 → 模型 API」页面配置，无需改代码或重启。

### 3. 启动

```bash
# 一键脚本（会自动装依赖并构建前端）
bash backend/start.sh

# 或者已构建好前端时
bash backend/start.sh --no-build

# Windows
scripts\start_windows.bat
```

打开 <http://127.0.0.1:5055>，确认服务正常：

```bash
curl -s http://127.0.0.1:5055/api/health
# {"infer_mode":"server","status":"ok","version":"2.3.0"}
```

角色入口：`/teacher`、`/student`、`/admin`；公用设备入口：`/classroom`、`/terminal`。
局域网学生访问：在「系统运维」把监听范围改为 `lan` 并重启，学生打开 `http://<教师机IP>:5055`。

### 运行测试

```bash
cd backend
./.venv/bin/python -m pytest
```

## 文档

- [项目架构介绍](项目架构介绍.md) — 系统形态、进程与线程模型、数据流
- [启动与关闭说明](启动与关闭说明.md) — 各平台启动方式、关闭、排障
- [部署与使用说明](backend/docs/部署与使用说明.md)
- [API 调用方法](backend/docs/API调用方法.md)
- [SciencePal Agent](backend/docs/SciencePal_Agent.md)
- [资源使用声明](资源使用声明.md) — 开源依赖、许可证与合规说明

## 说明

- 未配置模型 API 时系统仍可启动，判定退回 mock / 规则库（界面与流程完整，判定内容为模拟），系统运维页会如实显示「未配置 / 连不上」。
- 请勿把 `backend/.env`、`data/.env`、`data/lab.key`、`data/lab.db` 或 `backend/server/static/recordings/` 下的真实课堂数据提交到仓库，`.gitignore` 已默认忽略这些内容。
