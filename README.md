# FiveM server benchmarks

What a fresh FiveM server uses before anyone joins: three recipes from txAdmin's own list, three clean installs each, measured the same way.

| Median of 3 installs | Basic | ESX Legacy | Qbox |
| --- | --- | --- | --- |
| Recipe finished after | 2 s | 53 s | 120 s |
| All resources started after | 2 s | 7 s | 11 s |
| Resources started | 6 | 64 | 81 |
| Memory: FXServer and txAdmin | 286 MB | 440 MB | 502 MB |
| Memory: MariaDB | 101 MB | 122 MB | 114 MB |
| CPU: FXServer and txAdmin | 33% of one core | 37% of one core | 39% of one core |
| Server data folder | 14 MB | 127 MB | 203 MB |
| Downloaded from GitHub | <1 MB | 41 MB | 99 MB |

Measured on 22 December 2026 with FXServer build 38435 (txAdmin 8.1.2) and MariaDB 10.11. All runs are in [runs.csv](runs.csv), the medians in [medians.csv](medians.csv), and the raw result and logs of each run in [results/](results/).

The setup steps behind these installs are in our guide [How to make a FiveM server](https://rpscripts.net/how-to-create-a-fivem-server/).

## Read this before you quote a number

- **Nobody was connected.** Memory and CPU are the idle baseline ten minutes after the start. They say nothing about how many players a machine can hold.
- **Nothing was added to the recipes.** Real servers add scripts, maps, vehicles and clothing, and need more.
- **Linux in a sandbox.** FXServer ran in Docker with gVisor, limited to 2.5 CPU cores and 6 GB; MariaDB had 1 core and 1.5 GB. gVisor adds memory and CPU overhead, so an ordinary install can show lower values. Windows was not measured.
- **One rented virtual server, three runs each.** Its CPU model is hidden by the host ("QEMU Virtual CPU version 2.5+"), so use CPU values only to compare the recipes with each other. The spread between runs is visible in `runs.csv`.
- **The host paused now and then.** Five of the nine logs show the server standing still for 0.8 to 4.9 seconds during the ten-minute wait, three of them with txAdmin's "VPS freeze/lag" warning. All pauses ended before the 60-second sample began.
- **Recipes change.** Each result holds the SHA-256 of the recipe file it used. The resources a recipe downloads are not pinned.

## Columns

| Column | Meaning |
| --- | --- |
| `recipe_s` | From starting the recipe in txAdmin until txAdmin reports it done, polled once a second |
| `boot_s` | From saving the configuration until the last resource had started |
| `fx_container_mb`, `db_container_mb` | Memory of the FXServer container (with txAdmin) and the MariaDB container, without the inactive file cache, in MiB |
| `fx_container_peak_mb`, `db_container_peak_mb` | Highest memory of the container since its start, file cache included, so not comparable with the idle value |
| `fx_cpu_pct_of_core`, `db_cpu_pct_of_core` | CPU time over 60 seconds, as a share of one core |
| `resources_started` | Resources the console reported as started, txAdmin's `monitor` included |
| `server_folder_mb` | Size of the server data folder after the install, in MiB |
| `db_growth_mb`, `db_tables` | Growth of the MariaDB data folder and tables in the server's database. The basic recipe has no database |
| `download_mb` | Data received from GitHub during the run |

## Method

`measure.py` does one run like this:

1. Start empty containers for MariaDB and FXServer. The only internet access is through a gate that allows Cfx.re and GitHub hosts (`egress-gate.nginx.conf`).
2. Drive txAdmin's own setup: choose the recipe, enter key and database, run it.
3. Start the server with the recipe's `server.cfg`. The only added line is `sv_master1 ""`, so the test server offers no connect button in the public list.
4. Wait ten minutes after the last resource started, then sample for 60 seconds.
5. Save the numbers and logs, delete everything.

The script is published to show the method. It expects our test bed (container images, network, licence key file) and does not run elsewhere unchanged. `python3 summarize.py` rebuilds both CSV files from `results/`.

Secrets, public IP addresses and the licence owner's address are replaced in the logs.

## Reuse

Code and data are under the [MIT licence](LICENSE). Please link to the source when you use the numbers. Found a mistake? Open an issue.
