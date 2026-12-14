# Containers and memory: theory notes

Study notes for interviews, built from what happened in spec 004 T13 (`docs/architecture.md` section 10). Each section ends with the questions it answers.

## 1. Images and containers

- An **image** is a read-only template: a file system (the OS base, Python, the libraries, our code) plus settings such as the default command. It is built from a `Dockerfile` with `docker build`, in **layers**: each instruction adds one layer, and unchanged layers are reused from the cache on the next build ([Docker docs: what is an image](https://docs.docker.com/get-started/docker-concepts/the-basics/what-is-an-image/)).
- A **container** is a running (or stopped) instance of an image: the image's layers plus a thin writable layer on top, a process tree, and its own network and resource limits ([Docker docs: what is a container](https://docs.docker.com/get-started/docker-concepts/the-basics/what-is-a-container/)). Many containers can run from one image.
- **What survives what:**
  - Stopping and starting a container keeps its writable layer.
  - **Recreating** it (a new container from the image, same name) throws the writable layer away. Anything that must last goes in a **volume**.
  - **Volume:** storage managed by Docker that outlives containers (our `db-data`, which holds the dev database).
  - **Bind mount:** a host folder mounted into the container (our `.:/app`, so code changes are seen without rebuilding).

In this project: the image `whisper_rag_compose` is built from our `Dockerfile`; the containers `whisper_rag_service` (API) and `whisper_rag_db` (Postgres) are defined in `compose.yaml`.

## 2. Docker Compose

- `compose.yaml` describes **services** (each one becomes a container), volumes and networks. `docker compose up` creates what is missing and starts it.
- `docker compose up --build` rebuilds the images first. If a service's image or settings changed, compose **recreates** that container; otherwise it reuses it. `--force-recreate` recreates it anyway (useful to reset its counters).
- `docker compose exec <service> <cmd>` runs a new process **inside an existing container**, so it shares that container's memory limit.
- **Override files:** `docker compose -f compose.yaml -f other.yaml up` merges the second file over the first. This is how a setting is changed for one run without editing `compose.yaml` ([Docker docs: merge compose files](https://docs.docker.com/compose/how-tos/multiple-compose-files/merge/)).
- `docker compose down -v` deletes the volumes too, and with them the data. Never run it on the real project.

## 3. How Docker limits memory: cgroups

- Docker limits a container's resources with a Linux kernel feature called **control groups (cgroups)**. Each container gets its own cgroup; the kernel counts every page of memory used by its processes and enforces the limit ([kernel docs: cgroup v2](https://docs.kernel.org/admin-guide/cgroup-v2.html)).
- The kernel shows a cgroup as a folder of plain text files. Inside a container (cgroup v2) it is `/sys/fs/cgroup/`; read them with `docker exec <container> cat /sys/fs/cgroup/<file>`.
- Compose's `deploy.resources.limits.memory: 512M` becomes the file `memory.max`.

| File | What it says |
|---|---|
| `memory.max` | the limit (bytes) |
| `memory.current` | memory charged to the cgroup now: anonymous + file cache + some kernel memory |
| `memory.peak` | the highest `memory.current` since the cgroup was created |
| `memory.stat` | the breakdown; `anon` and `file` are the main lines |
| `memory.events` | counters: `max` = times usage hit the limit and the kernel had to reclaim; `oom_kill` = processes killed |
| `memory.swap.max`, `memory.swap.current`, `memory.swap.peak` | the swap limit, use now, highest use |

## 4. Anonymous memory and file memory (page cache)

The kernel sorts memory pages by what backs them ([kernel docs: memory management concepts](https://docs.kernel.org/admin-guide/mm/concepts.html)):

- **File memory (page cache):** a copy in RAM of a file on disk, e.g. a library (`libtorch.so`), Python source, a model file being read. If it hasn't been changed, the kernel can **drop it at any time** and read the file again later. Freeing it costs only speed.
- **Anonymous memory:** memory that belongs to no file: the heap, Python objects, the Whisper weights once loaded into tensors, the audio being processed. The kernel **cannot just drop it**: the program would lose data. It can only move it to swap, or kill the process.

**When a cgroup reaches its limit**, the kernel reclaims in this order:
1. It drops file cache.
2. It moves anonymous memory to swap, if swap is allowed.
3. If that is still not enough, the **OOM killer** kills a process in the cgroup.

So the real question for "does it fit?" is **how much anonymous memory it needs, counting what is in swap**. `memory.current` and `memory.peak` overstate it (they include file cache, which can be dropped). `anon` in `memory.stat` understates it when swap is on (it only counts pages still in RAM).

## 5. Swap

- **Swap** is disk space used as overflow RAM: the kernel writes rarely used anonymous pages there and reads them back when needed. It is much slower than RAM.
- **Docker's default:** if only `--memory` is set (and `--memory-swap` is not), the container may use **as much swap as its memory limit**: 512 MiB RAM + 512 MiB swap. To give it no swap, set RAM + swap equal to the RAM: `--memory-swap` = `--memory`, or `memswap_limit` in compose ([Docker docs: `--memory-swap` details](https://docs.docker.com/engine/containers/resource_constraints/#--memory-swap-details)). `docker inspect` shows it as `HostConfig.MemorySwap` (RAM + swap, in bytes).
- Whether the host has swap at all depends on the host: Docker Desktop's WSL 2 VM has some; a hosting platform may not. **Measure with the same swap setting as the target.**

## 6. The out-of-memory (OOM) kill and exit code 137

- When the kernel can't free enough memory in a cgroup, the OOM killer sends a process **SIGKILL** (signal 9). It can't be caught or handled: the process just stops, mid-request.
- A process killed by signal N exits with code **128 + N**, so a SIGKILL shows as **137** ([Bash manual: exit status](https://www.gnu.org/software/bash/manual/html_node/Exit-Status.html)). `docker inspect` also shows `State.OOMKilled: true`.
- **If the killed process isn't the container's main process**, the container keeps running. In our run 2, uvicorn's `--reload` parent survived and the worker died: the container looked healthy, but the API didn't answer. A health check that calls the API catches this; "container is running" does not.

## 7. RSS and other per-process numbers

- **RSS** (resident set size, `VmRSS` in `/proc/<pid>/status`) is the memory of one process that is in RAM now, including **shared** library pages. `VmHWM` is its highest RSS.
- RSS can be bigger than the container limit (we saw 567 MiB under a 512 MiB limit), because shared file pages are counted for every process that maps them and may have been dropped since. Per-process RSS is useful for comparing processes, not for "does it fit".

## 8. How to measure memory correctly (checklist)

1. Reproduce the target's limits: the same RAM limit **and the same swap** (none for a typical hosting plan) and the same command (no `--reload`).
2. Run the real workload (a request), not only startup; the largest input you allow if you can.
3. Read the kill counters first: `memory.events` `oom_kill`, `docker inspect` `OOMKilled` and the exit code. A kill is the answer.
4. For the size, use `anon` in `memory.stat` **plus** `memory.swap.current`, sampled during the request (a peak between samples is missed, so sample often).
5. Know what else runs in the cgroup: a `docker exec` is counted too.
6. Write down the method with the numbers, so someone else can repeat it.

## 9. Interview questions

- *What is the difference between an image and a container?* (section 1)
- *Where does a container's data go when you recreate it?* (section 1: the writable layer is lost; volumes survive)
- *How does Docker enforce a memory limit?* (section 3)
- *Your container shows 512 MiB used. Is it about to run out of memory?* (section 4: not necessarily; check what part is file cache)
- *What happens when a container reaches its memory limit?* (section 4: reclaim file cache, then swap, then the OOM killer)
- *Why did a container exit with code 137?* (section 6)
- *The container is "running" but the app doesn't answer. What could it be?* (section 6: a child process was OOM-killed)
- *How would you measure how much memory a service needs?* (section 8)
- *Tell me about a time an AI agent got something wrong and you caught it.* (`docs/architecture.md` section 10, "How the first result was caught")
