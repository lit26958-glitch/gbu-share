# DeepSeek AI 问答功能配置说明

这份说明给队员联调 AI 功能使用。项目不会把真实 API 密钥写进代码或仓库，推荐在部署机器上配置一次 `.env` 文件；之后普通用户只要打开网站并登录，就可以直接使用 AI。

## 0. 推荐配置方式：使用 `.env`

在项目根目录创建 `.env` 文件，内容参考：

```text
SECRET_KEY=替换成随机字符串
AI_ENABLED=1
DEEPSEEK_API_BASE=http://10.10.4.99:2025/v1
DEEPSEEK_API_KEY=替换成学校 DeepSeek 密钥
DEEPSEEK_MODEL=dsflash
AI_REQUEST_TIMEOUT=20
```

然后正常启动：

```powershell
.\.venv\Scripts\python.exe app.py
```

说明：
- `app.py` 启动时会自动读取项目根目录的 `.env`。
- `.env` 已被 `.gitignore` 忽略，不会被提交到仓库。
- 非调试模式必须配置自己的 `SECRET_KEY`，不要使用示例值或默认开发值。
- 只需要负责部署的人配置一次；其他访问网站的用户不需要配置任何环境变量。
- 如果服务器或实验室电脑已经通过系统环境变量配置了同名变量，系统环境变量优先生效。

## 1. 功能入口

- 登录后，网页右下角会出现 `AI` 问答按钮。
- 用户可以让 AI 总结网站内容、总结当前页面、查找站内笔记、推荐适合询问的发帖人。
- AI 只读取公开帖子、公开评论、公告和用户公开资料。
- AI 不读取密码、密钥、举报内容、后台管理数据。
- 聊天记录只保存在当前浏览器页面里，不写入数据库。

## 2. PowerShell 启动方式

在项目目录 `C:\Users\xiaoz\Documents\计算机网页` 打开 PowerShell，先设置环境变量：

```powershell
$env:AI_ENABLED="1"
$env:DEEPSEEK_API_BASE="http://10.10.4.99:2025/v1"
$env:DEEPSEEK_API_KEY="替换成学校 DeepSeek 密钥"
$env:DEEPSEEK_MODEL="dsflash"
```

然后启动 Flask：

```powershell
.\.venv\Scripts\python.exe app.py
```

如果没有虚拟环境，也可以使用：

```powershell
python app.py
```

浏览器打开：

```text
http://127.0.0.1:5000
```

## 3. 常见问题

### 页面提示“AI 服务暂未配置”

说明 Flask 启动时没有读到 `DEEPSEEK_API_KEY`。

处理方式：

1. 停掉当前 Flask 服务。
2. 在同一个 PowerShell 窗口重新设置 `DEEPSEEK_API_KEY`。
3. 重新运行 `python app.py` 或 `.\.venv\Scripts\python.exe app.py`。
4. 浏览器按 `Ctrl + F5` 强制刷新。

### 页面提示“AI 服务连接失败”

可能原因：

- 当前电脑不在校园网。
- `DEEPSEEK_API_BASE` 地址写错。
- 学校 DeepSeek 服务暂时不可访问。

检查地址：

```text
http://10.10.4.99:2025/v1
```

### 页面提示“提问太快”

后端做了简单限流。默认同一会话每 3 秒允许一次请求，可以等几秒再问。

## 4. 相关代码位置

- 后端 AI 接口：`app.py` 中的 `POST /api/ai/chat`
- 站内公开内容检索：`database.py` 中的 `get_ai_public_context`
- 前端 AI 浮窗：`static/site.js` 中的 `ensureAiAssistant`
- AI 样式：`static/style.css` 中的 `.ai-assistant`
- 环境变量示例：`.env.example`

## 5. 测试建议

登录后可以尝试这些问题：

- `请总结网站最近内容`
- `课程学习有什么笔记？`
- `我应该问谁关于 Flask？`
- 在帖子详情页点击 AI 后问：`总结当前页面`

如果 AI 能返回回答并带有参考来源链接，说明接入成功。
