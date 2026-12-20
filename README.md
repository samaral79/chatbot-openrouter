# chatbot-openrouter

A chat app for [OpenRouter](https://openrouter.ai), in Python. It comes as a terminal chatbot and a Qt desktop window, and the window can also generate images and videos. The interface is in Portuguese (Portugal).

## Features

**Terminal (`chat.py`)**
- Streaming replies rendered as Markdown, with token count and cost (from OpenRouter's `usage.cost`)
- Commands: `/modelo`, `/modelos`, `/sistema`, `/novo`, `/repetir`, `/desfazer`, `/conversas`, `/abrir`, `/guardar`, `/custo`, …
- Conversations saved automatically, `-c` continues the last one
- One-shot mode: `./chat.py "question"` or through a pipe

**Window (`chat_gui.py`)**: three sections, with Ctrl+1 / Ctrl+2 / Ctrl+3 to switch between them
- **Chat**: searchable conversation list, model picker with prices, system prompt, export to Markdown
- **Tools**: the model can read, search and edit files, run shell commands, fetch web pages, search the web, do maths and end the conversation. Anything that writes, runs or goes online asks for permission first and shows a preview or diff.
- **Images**: any OpenRouter model that outputs images, aspect ratio, a gallery, and reference images (📎, drag and drop, or Ctrl+V)
- **Videos**: OpenRouter's video models (asynchronous jobs), duration, resolution, aspect ratio, audio, an optional first frame, and a built-in player

## Setup

Needs Python 3.10+ and an OpenRouter API key.

```bash
pip install -r requirements.txt
export OPENROUTER_API_KEY=sk-or-...
```

The key is read from the environment. If it isn't there, the app also looks in `~/.config/environment.d/*.conf`.

```bash
python3 chatbot/chat.py          # terminal
python3 chatbot/chat_gui.py      # window
```

The default chat model is `openai/gpt-6-luna`. Change it with `-m` or `CHATBOT_MODEL`.

Optional: `ripgrep`, which the text-search tool uses, and `ffmpeg`, which makes the video thumbnails.

## Where things are saved

- Conversations, images and videos: `~/.local/share/chatbot/`
- Window settings: `~/.config/chatbot/chat-gui.conf`

## Files

| File | What it does |
|---|---|
| `chatbot/chat.py` | OpenRouter client, conversations, terminal app |
| `chatbot/ferramentas.py` | Tools the model can call |
| `chatbot/chat_gui.py` | Qt window and chat section |
| `chatbot/imagens.py`, `imagens_gui.py` | Image generation |
| `chatbot/videos.py`, `videos_gui.py` | Video generation |

## License

MIT
