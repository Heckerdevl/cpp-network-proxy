# Controlled demonstration

Run from the repository root after building. Use three PowerShell terminals.
The Python command starts a disposable origin serving only the public docs directory.
Pick a different free high port in all commands if 9000 is occupied.
Only use a trusted machine.

1. Start a local origin.

```powershell
python -m http.server 9000 --bind 127.0.0.1 --directory docs
```

2. Start the proxy in restricted demonstration mode.

```powershell
powershell.exe -NoProfile -ExecutionPolicy RemoteSigned -File .\scripts\run.ps1 -DemoPort 9000
```

3. Exercise the proxy. The bypass list is deliberately set to an unrelated name so curl sends loopback traffic through the proxy.

```powershell
curl.exe -q -i --noproxy unused.invalid -x http://127.0.0.1:8888 http://127.0.0.1:9000/design.md
curl.exe -q -I --noproxy unused.invalid -x http://127.0.0.1:8888 http://127.0.0.1:9000/design.md
curl.exe -q -i --noproxy unused.invalid -x http://127.0.0.1:8888 http://blocked.test/
Get-Content logs/access.log -Tail 3
```

Expect 200 with content, 200 headers only, then 403. Use Ctrl+C in both server terminals. On Linux substitute python3, ./build/proxy, curl and tail -3 logs/access.log. The automated suite adds a POST echo origin, a synchronized four-client test and a gated 8 MiB transfer. See [sample log](sample.log).

## Docker verification

Use a local Linux Docker engine, Python 3.9+ on the host and a terminal at the project root. The build and helper image pulls require registry access. Runtime HTTP traffic stays on loopback. The Docker job uses these same commands.

```sh
docker build --tag cpp-http-proxy:local .
python3 tests/docker_smoke.py
```

The build uses the GCC 14 Bookworm image and statically links the compiler's C++ runtime. The final Debian Bookworm slim stage contains the executable and production configuration. It has no test origin, compiler or curl dependency. The log directory belongs to user 65532. Only the listed source files, headers and configuration enter the build context.

The [smoke test](../tests/docker_smoke.py) checks the image user and starts a disposable instance with `--network=none`, all capabilities dropped, no new privileges, a 128 MiB memory limit and a 64-process limit. It mounts [a test configuration](../tests/docker.conf) read-only, enables caching and restricts the demo origin to 127.0.0.1:9000. A disposable Python helper joins that network namespace and runs both client and origin. It checks the body, Age on reuse, a single origin fetch and two 403 denials. The host checks log redaction, the shutdown counters and a zero exit code. The helper exits automatically and the script removes its own disposable proxy container in a finally block.

To check the default configuration separately, run the image in the foreground and stop it with Ctrl+C.

```sh
docker run --rm --network=none --cap-drop=ALL --security-opt=no-new-privileges \
  --memory=128m --pids-limit=64 cpp-http-proxy:local
```

Expect the listener at 127.0.0.1:8888 inside the container. The host cannot reach that namespace through its own localhost. Leave host networking and port publishing disabled. Access logs disappear with the disposable container. No image push or registry login is part of the workflow.

The native Windows smoke client was exercised locally. Docker image construction, container behavior and GitHub-hosted jobs await execution.
