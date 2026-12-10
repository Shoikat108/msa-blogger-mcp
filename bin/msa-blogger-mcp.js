#!/usr/bin/env node
"use strict";

const path = require("path");
const { spawn, spawnSync } = require("child_process");

const rootDir = path.resolve(__dirname, "..");
const srcDir = path.join(rootDir, "src");

function findPython() {
  const explicit = process.env.MSA_BLOGGER_PYTHON || process.env.PYTHON;
  const candidates = [];
  if (explicit) {
    candidates.push([explicit, []]);
  }
  if (process.platform === "win32") {
    candidates.push(["py", ["-3"]], ["python", []], ["python3", []]);
  } else {
    candidates.push(["python3", []], ["python", []]);
  }

  for (const [cmd, prefix] of candidates) {
    const res = spawnSync(cmd, [...prefix, "-c", "import sys; assert sys.version_info >= (3, 9)"], {
      stdio: "ignore",
      windowsHide: true,
    });
    if (res.status === 0) {
      return { cmd, prefix };
    }
  }
  return null;
}

const py = findPython();
if (!py) {
  process.stderr.write(
    "Error: Python 3.9+ is required to run msa-blogger-mcp.\n" +
      "Install Python 3.9+ (or set MSA_BLOGGER_PYTHON to your python3 executable path) and try again.\n"
  );
  process.exit(1);
}

const env = Object.assign({}, process.env);
env.PYTHONPATH = env.PYTHONPATH ? srcDir + path.delimiter + env.PYTHONPATH : srcDir;
env.PYTHONUNBUFFERED = "1";

const child = spawn(py.cmd, [...py.prefix, "-m", "msa_blogger_mcp", ...process.argv.slice(2)], {
  stdio: "inherit",
  env,
  windowsHide: true,
});

for (const sig of ["SIGINT", "SIGTERM"]) {
  process.on(sig, () => {
    if (!child.killed) {
      child.kill(sig);
    }
  });
}

child.on("error", (err) => {
  process.stderr.write(`Failed to start msa-blogger-mcp: ${err.message}\n`);
  process.exit(1);
});

child.on("exit", (code, signal) => {
  if (signal) {
    process.kill(process.pid, signal);
  } else {
    process.exit(code === null ? 1 : code);
  }
});
