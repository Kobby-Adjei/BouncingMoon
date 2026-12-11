# Bring a cloud VM

Run your notebook's experiments on a GPU machine you rent from AWS, Lambda Labs, Google Cloud or Azure. You pay the
cloud company directly. BouncingMoon adds nothing to that bill.

## 1. Rent a GPU machine

Start a full virtual machine with an NVIDIA GPU and an image that already has Docker with GPU support:

| Company | Machine | Image |
|---|---|---|
| AWS (EC2) | `g6.xlarge` (L4) or `g5.xlarge` (A10G) | *Deep Learning Base GPU AMI (Ubuntu)* |
| Lambda Labs | any 1× GPU instance | the default, Lambda Stack |
| Google Cloud | `g2-standard-4` (L4) | a *Deep Learning VM* with CUDA |
| Azure | an `NC`-series VM | *Data Science Virtual Machine (Ubuntu)* |

New cloud accounts often start with a GPU limit of zero: ask the company to raise it first.

## 2. Paste the notebook's command

In your notebook, open **Where code runs → Connect a computer**, name the machine (for example `aws-l4`), and press
**Get the command**. SSH into the machine, paste the command, and add `> runner.log 2>&1 &` with `nohup` in front so it
keeps going after you close SSH:

```bash
curl -fsSL https://bouncingmoon.space/cli.py -o cli.py && python3 cli.py join https://bouncingmoon.space <code> && nohup python3 cli.py --as aws-l4 runner > runner.log 2>&1 &
```

## 3. Tick it and run

The machine shows as **Connected** under **Your computers**, with its GPU. Tick it, and approved runs go there.

When you're done, **stop** the machine in the cloud's console to stop paying for the GPU. Runs waiting for it move to
another machine in the notebook.

---

## How heavy a job it takes

| | Limit |
|---|---|
| GPU and memory | Whatever you rent: one L4 up to 8× H100. A run that asks for a GPU gets all of the machine's GPUs. |
| Length of one run | Up to 6 hours. |
| Runs at once | One per machine. Connect more machines to run more at once: each run goes to whichever is free. |
| Files in | Lab files up to 500 MB each. A run can also fetch a dataset or model if you approve its internet use. |
| Files out | Up to 20 files per run come back to the notebook. |

Each run gets its own container. It sees only its own folder, has no internet unless you approved it, and has its
packages installed before it starts. To cap one run, add `--cpus 4 --memory 16g` after `runner`.

**RunPod and Vast.ai** rent you a container, not a full machine, so Docker can't run inside it. Use
`runner --no-container` there, and only for code you trust: runs aren't sealed off from the internet.

## Keep it running after a reboot

`nohup` survives closing SSH, not a reboot. To survive both, make it a service (replace `aws-l4` and `ubuntu`):

```bash
sudo tee /etc/systemd/system/bouncingmoon-runner.service >/dev/null <<'EOF'
[Unit]
After=network-online.target docker.service
[Service]
User=ubuntu
WorkingDirectory=/home/ubuntu
ExecStart=/usr/bin/python3 /home/ubuntu/cli.py --as aws-l4 runner
Restart=always
[Install]
WantedBy=multi-user.target
EOF
pkill -f "cli.py --as aws-l4 runner"; sudo systemctl enable --now bouncingmoon-runner
```

## When something goes wrong

| What you see | What to do |
|---|---|
| It never shows as Connected | Read `runner.log`. A code older than 24 hours has expired: get a new one. |
| Connected, but no GPU listed | Run `nvidia-smi`. If it fails, the image has no GPU driver: use an image from step 1. |
| `could not select device driver` | Install the [NVIDIA Container Toolkit](https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/latest/install-guide.html), then start the runner again. |
| `permission denied` on `docker.sock` | Run `sudo usermod -aG docker $USER`, log out and back in, then start the runner again. |
| The disk fills up | Run `docker system prune -af` when no run is going. |
