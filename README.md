# H Docker

**H Docker** is a zero build ARM64 it is ready monitoring dashboard built for **Raspberry Pi 5 (64-bit Raspberry Pi OS Lite)** and Linux/x86 64 hosts using **FastAPI**, **psutil**, **Docker SDK**, **SQLite**, **Server Sent Events (SSE)**, **Tailwind CSS**, and **Chart.js**.

## Features

- **Live System Metrics:** detects CPU usage physical core count SoC temperature (`°C` from `/sys/class/thermal` on the Raspberry Pi 5), RAM used/total and Disk space used/total and 5 minute rolling CPU and RAM line charts updated every 2 seconds via SSE (`/api/stream`).

- **Docker Container Monitor:** so what it does is it lists running and stopped containers with name, image, status badge, and uptime, with a UI warning when the Docker daemon/socket is unavailable or stoped.

- **Real-Time Alerts & History:** it tracks container crashes (`running`--> `exited`/`dead`), recoveries, and configurable CPU/RAM thresholds. Sends async JSON webhooks to Discord, Telegram, or any webhook endpoint and logs events in SQLite (`metrics.db` with WAL mode).

- **Theme Switcher:** just another feature to make it cool it Switches between **Cyber Dark**, **Nord**, and **Terminal Green**, persisted in `localStorage`. my own favourite is what i call it terminal green wich looks like hacking terminal, but please be carefull maby ur eyes will hurt of awsomeness :).

## Setup on Raspberry Pi 5 (64-bit OS Lite) - Docker Compose

1. Install Docker Engine & Compose plugin (if not installed yet):
   ```sh
   curl -fsSL https://get.docker.com | sh
   sudo usermod -aG docker $USER
   newgrp docker
   ```
2. (Optional) but u do not need to configure alerts by copying `.env.example` to `.env`:
   ```sh
   cp .env.example .env
   nano .env
   ```
3. Then Build and launch **H Docker** (`python:3.12-slim` pulls `linux/arm64` automatically):
   ```sh
   docker compose up -d --build
   ```
4. Open the dashboard from any browser on your network (my favourite tip to u once it is about having a server is by using tailscale really is a game changer)
   ```sh
   `http://raspberrypi.local:8000` or `http://YOURPIIP:8000`
   ```
## Serup for PC (Bare Metal Python on Raspberry Pi OS Lite / Local Dev)

1. Install Python `venv` support on Raspberry Pi OS Lite (only needed once on Lite OS):
   ```sh
   sudo apt update && sudo apt install -y python3-venv
   ```
2. Create a virtual environment and install dependencies:
   ```sh
   python3 -m venv .venv
   source .venv/bin/activate
   pip install -r requirements.txt

   *(On Windows PowerShell, use this: `python -m venv .venv` and `.\.venv\Scripts\Activate.ps1`.)*
   ```
3. Run the FastAPI server bound to all interfaces (`0.0.0.0`):

   ```sh
   uvicorn backend.main:app --host 0.0.0.0 --port 8000
   ```
4. Then u can open open:

   ```sh
   `http://YOURPIIP:8000` (or `http://localhost:8000` locally).
   ```

## Project Structure
```sh
backend/
---main.py             # FastAPI app, SSE /api/stream, REST endpoints
---metrics.py          # psutil hardware and Pi thermal collector
---docker_monitor.py   # Docker SDK wrapper with safe fallback
---alerts.py           # State change detector and SQLite (WAL) that sends also webhook alerts

frontend/
---index.html          # One page Tailwind + Chart.js dashboard

main folder/
requirements.txt
Dockerfile
docker-compose.yml
.env.example
README.md
```
## Thanks to them and thier repo now i understand:

https://github.com/zjesko/fastapi-monitoring

https://github.com/topics/monitoring-dashboard

https://github.com/Iris408/pulse-monitoring

## How did i use AI:

- It helped me understand the concepts of the projects done by the creators from the link above.
- It gave me examples to work with with understanding the use and funcunality of new libraries to me.
- Debugging 4 bugs from main.py and 2 bugs from alerts.py and understod them.
- The AI did not build the project by it's self and i structurized the idea and coded and learned and explored during my exams and away from my parents in an another country alone for almost 5 months have mercy on me and give me more than u think i should be given please.
- Without AI i wouldn't easily learnt or achived my goals so please do not see me as loser or a vibe coder ;( i worked hard and AI explained to me easily
- I expermented this project with an ai model to make a feature i coouldn't understand how it works and it done a great job and i am not proud that i used ai for that and i wish i didn't but anyway i promess that this feature was improtant and it was about getting the ip address of the server and merging ith the ports to have a ready link to open instead of needing to grab the ip and the port everytimg the network changes or somthing and also shows another version of that for tailscale please i just needed that i hated every time i test something then i go through this loop and i couldn't link or do that by my own, sorry. and by the way i hated what it done to commits so another sorry for that.

## Just to track my plan i am tring to add these features:
- Show docker containers ports with ip + tailscale ip if exists
- fix the host name
- add be able to control the how many secs between every data
- add my icon in the eb it's self and the tab also