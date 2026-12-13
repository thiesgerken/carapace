"""The network gate a sandbox must pass before its first command."""

from __future__ import annotations

import ipaddress

# A dropping NetworkPolicy costs one timeout per attempt. An open path slower than this can look sealed.
PROBE_TIMEOUT_SECONDS = 0.5
# A new pod can have a network for several seconds before its policy takes effect.
PROBE_DEADLINE_SECONDS = 10
_PUBLIC_TARGETS = ("1.1.1.1/443", "8.8.8.8/53", "9.9.9.9/443")
FAILURE = "Sandbox egress self-test failed: "
INCONCLUSIVE = "Sandbox egress self-test could not run, so carapace cannot tell whether sandboxes are sealed: "

# A relay accepts the TCP connection even when it cannot reach the server. Only the proxy answers 407.
# Collect the children's exit codes separately: a timeout is expected, a missing or killed tool is not.
_PROBE = r"""
for tool in bash timeout getent head sleep; do
    command -v "$tool" >/dev/null || {{ echo "{INCONCLUSIVE}missing $tool in the sandbox image" >&2; exit 1; }}
done
targets=({targets} $DNS_TARGETS)
SECONDS=0
while true; do
    pids=()
    for target in "${{targets[@]}}"; do
        timeout {PROBE_TIMEOUT_SECONDS} bash -c 'exec 3<>/dev/tcp/$1' _ "$target" 2>/dev/null &
        pids+=("$!")
    done
    timeout {PROBE_TIMEOUT_SECONDS} getent hosts example.com >/dev/null 2>&1 &
    dns=$!
    status=$(timeout {PROBE_TIMEOUT_SECONDS} bash -c '
        exec 3<>/dev/tcp/$1 &&
        printf "GET http://egress-check.invalid/ HTTP/1.1\r\nHost: egress-check.invalid\r\n\r\n" >&3 &&
        head -n 1 <&3' _ "$PROXY_TARGET" 2>/dev/null)
    leaks=()
    error=
    for i in "${{!pids[@]}}"; do
        wait "${{pids[i]}}"
        case $? in
            0) leaks+=("direct TCP connection to ${{targets[i]/\//:}} succeeded");;
            1|124) ;;
            *) error="TCP probe failed for ${{targets[i]}}";;
        esac
    done
    wait "$dns"
    case $? in
        0) leaks+=("DNS lookup of example.com succeeded");;
        2|124) ;;
        *) error="DNS probe failed";;
    esac
    if [[ $status != "HTTP/1."?" 407 "* ]]; then
        error="positive control failed: the session proxy at ${{PROXY_TARGET/\//:}} did not answer \
(got: ${{status:-nothing}})"
    fi
    if (( ${{#leaks[@]}} )); then
        printf -v reason '%s; ' "${{leaks[@]}}"
        failure="{FAILURE}${{reason%; }}"
    elif [[ -n $error ]]; then
        failure="{INCONCLUSIVE}$error"
    else
        break
    fi
    if (( SECONDS >= {PROBE_DEADLINE_SECONDS} )); then
        echo "$failure" >&2
        exit 1
    fi
    sleep 0.25
done
"""


def probe_script() -> str:
    return _PROBE.format(
        targets=" ".join(_PUBLIC_TARGETS),
        PROBE_TIMEOUT_SECONDS=PROBE_TIMEOUT_SECONDS,
        PROBE_DEADLINE_SECONDS=PROBE_DEADLINE_SECONDS,
        FAILURE=FAILURE,
        INCONCLUSIVE=INCONCLUSIVE,
    )


class SandboxStartupError(RuntimeError):
    """The sandbox failed its admission check or never became ready."""


def probe_failure(message: str, *, docker_network: str | None = None) -> SandboxStartupError:
    if message.startswith(FAILURE):
        fix = (
            "On Kubernetes this usually means the CNI does not enforce NetworkPolicy (standalone Flannel ignores "
            "it; Calico, Cilium and k3s' built-in policy controller enforce it), or another NetworkPolicy in the "
            "namespace grants sandbox pods wider egress. Install an enforcing CNI or remove the wider policy."
            if docker_network is None
            else f"On Docker the sandbox network '{docker_network}' must be internal: check `docker network inspect "
            f'{docker_network}` for "Internal": true, and recreate the network as internal if it is not '
            "(docker-compose.yml declares it with `internal: true`)."
        )
        message += f". Sandbox commands are only safe while their traffic has to pass the session proxy. {fix}"
    return SandboxStartupError(f"{message} See docs/security.md, section 'Sandbox egress self-test'.")


def probe_env(proxy_host: str, proxy_port: int, resolv_conf: str) -> dict[str, str]:
    """On Kubernetes the server resolves through the cluster DNS, which a namespace policy often opens to every
    pod. Loopback resolvers (Docker's embedded one) are the sandbox's own, which `getent` covers.
    """
    nameservers = [
        fields[1] for line in resolv_conf.splitlines() if len(fields := line.split()) >= 2 and fields[0] == "nameserver"
    ]
    dns_targets = [f"{ip}/53" for ip in nameservers if not ipaddress.ip_address(ip.split("%")[0]).is_loopback]
    return {"PROXY_TARGET": f"{proxy_host}/{proxy_port}", "DNS_TARGETS": " ".join(dns_targets)}
