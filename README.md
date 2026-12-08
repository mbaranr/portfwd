# portfwd

A small terminal UI for SSH port forwards. Pick a host from `~/.ssh/config`, type
the ports, and each one becomes an `ssh -N -L` tunnel you can start, stop, restart
and watch. Tunnels keep running after you quit, and portfwd finds them again the
next time it opens.

```
 Status       Name     Host      Listens on       Forwards to                    PID
 ● up         jupyter  compute1  localhost:8888   localhost:8888 (from compute1)  41233
 ● up                  compute1  localhost:8889   localhost:8889 (from compute1)  41240
 ✖ exited              compute2  localhost:8240   localhost:8240 (from compute2)        Permission denied (publickey).
```

## Install

```bash
uv tool install -e ~/repos/portfwd    # puts `portfwd` on your PATH
# or, without installing:
uv run --project ~/repos/portfwd portfwd
```

## TUI

Run `portfwd`.

| Key     | Action                                                   |
|---------|----------------------------------------------------------|
| `a`     | Add forwards (one per port; `8888, 8889, 8240` adds three) |
| `space` | Start or stop the selected forward                       |
| `r`     | Restart the selected forward                             |
| `e`     | Edit the selected forward                                |
| `d`     | Delete the selected forward (stops it first)             |
| `s`/`x` | Start all / stop all                                     |
| `l`     | Show the ssh log for the selected forward                |
| `q`     | Quit (tunnels keep running)                              |

In the port field, `8888` means the same port on both ends, and `8080:80`
means local 8080 to remote 80. Tick **Reverse** for `-R`, which opens the
port on the remote and points it back at this machine.

## CLI

The same actions work from scripts:

```bash
portfwd add compute1 8888,8889,8240 --up   # add and start
portfwd ls                                 # status of everything
portfwd down compute1                      # stop by host, name, id or port
portfwd up 8888
portfwd rm 8240
```

## How it works

- Forwards are saved in `~/.config/portfwd/forwards.json`.
- Each running forward is its own `ssh` process in its own session, started
  with `ExitOnForwardFailure`, keepalives and `BatchMode`. `BatchMode` makes
  ssh fail instead of waiting at a password prompt, so you need key or agent
  auth.
- PIDs and per-forward ssh logs live in `~/.local/state/portfwd/`. Before
  portfwd trusts a saved pid, it checks `/proc` to confirm the process is still
  that same tunnel.
- **Up** means the ssh process is alive and the local port is listening.
  **Exited** shows the last line ssh wrote to its log.

## Tests

```bash
uv run pytest
```

The tests use a fake `ssh`, so they never connect to anything.
