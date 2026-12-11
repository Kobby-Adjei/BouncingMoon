# Bring a cloud VM

Run your notebook's experiments on a GPU machine you rent from AWS, Lambda Labs, Google Cloud or Azure. The machine
joins your notebook the same way a computer at home does, and appears in **Where code runs** next to Modal.

You pay the cloud company directly for the machine. BouncingMoon adds nothing to that bill.

## What you need

- An account with a cloud company, and permission to start GPU machines. New accounts often start with a GPU limit of
  zero, so ask for a higher limit first. It can take a day.
- A notebook where you are the head.
- About 15 minutes.

## 1. Rent the machine

Choose a **full virtual machine** with an NVIDIA GPU, Ubuntu, and Docker with GPU support already installed:

| Company | What to start | Image |
|---|---|---|
| AWS (EC2) | `g6.xlarge` (L4, 24 GB) or `g5.xlarge` (A10G, 24 GB). Bigger: `p4d`/`p5` (A100/H100). | An AWS *Deep Learning Base GPU AMI (Ubuntu)* |
| Lambda Labs | Any 1× GPU instance (A10, A100, H100) | The default, Lambda Stack |
| Google Cloud | A `g2-standard-4` (L4), or an `a2` (A100) | A *Deep Learning VM* image with CUDA |
| Azure | An `NC`-series VM (T4, A100 or H100) | The *Data Science Virtual Machine (Ubuntu)* |

Prices change often, so check the company's own price page. Most bill by the second or the minute while the machine is
on.

**RunPod and Vast.ai** rent you a container, not a full machine, and Docker usually can't run inside one. They still
work, but only with `--no-container` in step 3. Then runs aren't sealed off from the internet, so use them only for
code you trust.

**Network:** the machine only needs to reach the internet over HTTPS. It fetches its work from BouncingMoon, so you
don't open any port except SSH for yourself.

Check the GPU works inside Docker. SSH into the machine and run:

```bash
docker run --rm --gpus all ubuntu nvidia-smi
```

It should print a table with your GPU. If it says `could not select device driver`, install the
[NVIDIA Container Toolkit](https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/latest/install-guide.html),
then run it again.

## 2. Get the command from your notebook

In the notebook, open **Where code runs**, then **Connect a computer**. Name the machine, for example `aws-l4`, and
press **Get the command**. Copy it. It looks like this:

```bash
curl -fsSL https://bouncingmoon.space/cli.py -o cli.py && python3 cli.py join https://bouncingmoon.space <code> && python3 cli.py --as aws-l4 runner
```

The code works once and expires in 24 hours. Keep it to yourself: it lets a machine join your notebook.

## 3. Connect the machine

Paste the command into the machine's SSH session and press Enter. Within a few seconds the machine shows as
**Connected** under **Your computers** in **Where code runs**, with its GPU listed. Tick it to offer it to this
notebook.

The runner stops when you close SSH. To keep it running, make it a service. Replace `aws-l4` with your machine's name
and `ubuntu` with your user name:

```bash
sudo tee /etc/systemd/system/bouncingmoon-runner.service >/dev/null <<'EOF'
[Unit]
Description=BouncingMoon runner
After=network-online.target docker.service
Wants=network-online.target

[Service]
User=ubuntu
WorkingDirectory=/home/ubuntu
ExecStart=/usr/bin/python3 /home/ubuntu/cli.py --as aws-l4 runner
Restart=always
RestartSec=10

[Install]
WantedBy=multi-user.target
EOF
sudo usermod -aG docker ubuntu
sudo systemctl enable --now bouncingmoon-runner
```

Now the runner comes back after a reboot or a crash. See what it's doing with `journalctl -u bouncingmoon-runner -f`.

## 4. Run

Approve a run as usual. If the notebook has more than one machine, a run goes to whichever is free, or choose with
**Run it elsewhere**.

Each run gets its own Docker container:
- Only the run's folder is shared with it.
- It has no internet, unless the run asked for it and you approved that.
- Its packages are installed first, in a separate step, then the run starts offline.
- It sees the GPU when the run asks for one.

To cap what one run may use, add `--cpus 4 --memory 16g` to the runner line.

## 5. Stop paying

A machine that's switched on costs money even when it's idle. When you're done:

- **Stop** it to pay only for its disk. Start it again later and the runner reconnects by itself.
- **Terminate** it to pay nothing. Then untick it in **Where code runs**.

While the machine is off it shows as **Offline**, and runs waiting for it move to another machine in the notebook.

## When something goes wrong

| What you see | What to do |
|---|---|
| The machine never shows as Connected | Check that the command is still running and there's no error in the SSH window. A code older than 24 hours has expired: get a new one. |
| Connected, but no GPU listed | Run `nvidia-smi` on the machine. If it fails, the image has no GPU driver: start the machine again from one of the images above. |
| A run fails with `could not select device driver` | Install the NVIDIA Container Toolkit (step 1), then restart the runner. |
| `permission denied` on `docker.sock` | Run `sudo usermod -aG docker $USER`, then log out and back in. |
| The disk fills up | Old images build up. Run `docker system prune -af` when no run is going. |
