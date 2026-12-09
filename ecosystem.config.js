const fs = require("fs");
const path = require("path");

// start.py switches to the project venv by itself; the follow-up workers do not. Under plain `python3` they run on
// the system Python and miss every installed package (ModuleNotFoundError: No module named 'dotenv'), and after a
// server reboot PM2's PATH has no activated venv either. So the workers get the venv's python explicitly.
const venvPython = path.join(__dirname, "venv", "bin", "python");
const workerPython = fs.existsSync(venvPython) ? venvPython : "python3";

module.exports = {
  apps: [
    {
      name: "bot-api",
      script: "start.py",
      interpreter: "python3",
      autorestart: true,
      restart_delay: 3000,
      max_memory_restart: "1G",
      watch: false,
      env: {
        NODE_ENV: "production",
        PYTHONUNBUFFERED: "1"
      }
    },
    {
      name: "whatsapp-followup-worker",
      script: "src/workers/whatsapp_followup_worker.py",
      interpreter: workerPython,
      autorestart: true,
      restart_delay: 5000,
      max_memory_restart: "500M",
      watch: false,
      env: {
        NODE_ENV: "production",
        PYTHONUNBUFFERED: "1"
      }
    },
    {
      name: "facebook-followup-worker",
      script: "src/workers/facebook_followup_worker.py",
      interpreter: workerPython,
      autorestart: true,
      restart_delay: 5000,
      max_memory_restart: "500M",
      watch: false,
      env: {
        NODE_ENV: "production",
        PYTHONUNBUFFERED: "1"
      }
    },
    {
      name: "instagram-followup-worker",
      script: "src/workers/instagram_followup_worker.py",
      interpreter: workerPython,
      autorestart: true,
      restart_delay: 5000,
      max_memory_restart: "500M",
      watch: false,
      env: {
        NODE_ENV: "production",
        PYTHONUNBUFFERED: "1"
      }
    }
  ]
};

