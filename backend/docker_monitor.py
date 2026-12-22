"""Docker container monitor with safe fallback when Docker is unavailable."""

from __future__ import annotations
import os
from datetime import datetime, timezone
from typing import Any
import psutil
import docker
from docker.errors import DockerException

DOCKER_SOCKET_PATH = "/var/run/docker.sock"

def _parse_iso_datetime(value: str | None) -> datetime | None:
    """Parse Docker's RFC3339Nano timestamp safely."""
    if not value or value.startswith("0001-01-01"):
        return None
    cleaned = value.strip()
    if cleaned.endswith("Z"):
        cleaned = cleaned[:-1] + "+00:00"
    if "." in cleaned:
        head, tail = cleaned.split(".", 1)
        tz = ""
        for sep in ("+", "-"):
            if sep in tail:
                frac, tz_part = tail.split(sep, 1)
                tz = sep + tz_part
                tail = frac
                break
        cleaned = f"{head}.{tail[:6]}{tz}"
    try:
        dt = datetime.fromisoformat(cleaned)
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return None




def _format_duration(seconds: float) -> str:
    """Format seconds into a concise human-readable duration."""
    total = max(0, int(seconds))
    days, rem = divmod(total, 86400)
    hours, rem = divmod(rem, 3600)
    minutes, secs = divmod(rem, 60)
    if days > 0:
        return f"{days}d {hours}h"
    if hours > 0:
        return f"{hours}h {minutes}m"
    if minutes > 0:
        return f"{minutes}m {secs}s"
    return f"{secs}s"




def _compute_uptime(status: str, state: dict[str, Any]) -> str:
    """Return container uptime when running, or time since exit when stopped."""
    now = datetime.now(timezone.utc)
    if status in ("running", "restarting"):
        started_at = _parse_iso_datetime(state.get("StartedAt"))
        if started_at:
            return f"Up {_format_duration((now - started_at).total_seconds())}"
        return "Running"
    
    finished_at = _parse_iso_datetime(state.get("FinishedAt"))
    if finished_at:
        return f"Exited {_format_duration((now - finished_at).total_seconds())} ago"
    return "-"


def _get_host_ips() -> dict[str, str]:
    """Get all host IP addresses including Tailscale IP if available."""
    ips = {"host": None, "tailscale": None}
    
    try:
        addrs = psutil.net_if_addrs()
        for iface_name, iface_addrs in addrs.items():
            for addr in iface_addrs:
                if addr.family == 2:  # AF_INET (IPv4)
                    ip = addr.address
                    # Skip loopback
                    if ip.startswith("127."):
                        continue
                    
                    # Check if Tailscale (100.64.0.0/10 CGNAT range or tailscale interface)
                    if iface_name.startswith("tailscale") or ip.startswith("100."):
                        octets = ip.split(".")
                        if len(octets) == 4:
                            first_octet = int(octets[0])
                            second_octet = int(octets[1])
                            # 100.64.0.0/10 means first octet is 100 and second octet is 64-127
                            if first_octet == 100 and 64 <= second_octet < 128:
                                ips["tailscale"] = ip
                                continue
                    
                    # Use first non-loopback IP as host IP
                    if ips["host"] is None:
                        ips["host"] = ip
    except Exception:
        pass
    
    return ips


def _extract_port_mappings(container: Any, host_ips: dict[str, str]) -> list[dict[str, str]]:
    """Extract container port mappings with host IP addresses."""
    ports = []
    
    try:
        attrs = container.attrs or {}
        network_settings = attrs.get("NetworkSettings", {})
        port_bindings = network_settings.get("Ports", {})
        
        if not port_bindings:
            return ports
        
        for container_port, host_bindings in port_bindings.items():
            if not host_bindings:
                continue
            
            for binding in host_bindings:
                host_ip = binding.get("HostIp", "0.0.0.0")
                host_port = binding.get("HostPort", "")
                
                # If bound to 0.0.0.0, show actual host IPs
                if host_ip == "0.0.0.0" or host_ip == "":
                    if host_ips["host"]:
                        ports.append({
                            "container_port": container_port,
                            "host": f"{host_ips['host']}:{host_port}",
                            "type": "host"
                        })
                    if host_ips["tailscale"]:
                        ports.append({
                            "container_port": container_port,
                            "host": f"{host_ips['tailscale']}:{host_port}",
                            "type": "tailscale"
                        })
                else:
                    ports.append({
                        "container_port": container_port,
                        "host": f"{host_ip}:{host_port}",
                        "type": "specific"
                    })
    except Exception:
        pass
    
    return ports

class DockerMonitor:
    """Wraps the Docker SDK to list containers without raising on daemon errors."""

    def __init__(self) -> None:
        self._client: docker.DockerClient | None = None

    def _get_client(self) -> docker.DockerClient:
        """Create or reuse a Docker client targeting /var/run/docker.sock when present."""
        if self._client is not None:
            return self._client

        docker_host = os.getenv("DOCKER_HOST", "").strip()
        if docker_host:
            self._client = docker.DockerClient(base_url=docker_host, timeout=3)
        elif os.path.exists(DOCKER_SOCKET_PATH):
            self._client = docker.DockerClient(
                base_url=f"unix://{DOCKER_SOCKET_PATH}", timeout=3
            )
        else:
            self._client = docker.from_env(timeout=3)
        return self._client

    def _reset_client(self) -> None:
        if self._client is not None:
            try:
                self._client.close()
            except Exception:
                pass
            self._client = None

    def collect(self) -> dict[str, Any]:
        """Return container list and Docker daemon availability status."""
        try:
            client = self._get_client()
            raw_containers = client.containers.list(all=True)
        except PermissionError:
            self._reset_client()
            return {
                "available": False,
                "error": "Permission denied accessing Docker socket (/var/run/docker.sock).",
                "containers": [],
                "summary": {"total": 0, "running": 0, "stopped": 0},
            }
        except FileNotFoundError:
            self._reset_client()
            return {
                "available": False,
                "error": "Docker socket not found. Is Docker running or mounted?",
                "containers": [],
                "summary": {"total": 0, "running": 0, "stopped": 0},
            }
        except DockerException as exc:
            self._reset_client()
            return {
                "available": False,
                "error": f"Docker daemon unavailable: {exc}",
                "containers": [],
                "summary": {"total": 0, "running": 0, "stopped": 0},
            }
        except Exception as exc:
            self._reset_client()
            return {
                "available": False,
                "error": f"Unable to connect to Docker: {exc}",
                "containers": [],
                "summary": {"total": 0, "running": 0, "stopped": 0},
            }

        containers: list[dict[str, Any]] = []
        running_count = 0
        
        # Get host IPs once for all containers
        host_ips = _get_host_ips()

        for container in raw_containers:
            attrs = container.attrs or {}
            state = attrs.get("State") or {}
            status = (container.status or state.get("Status") or "unknown").lower()
            if status == "running":
                running_count += 1
            image_tags = container.image.tags if container.image else []
            image_name = (
                image_tags[0]
                if image_tags
                else (attrs.get("Config", {}).get("Image") or container.short_id)
            )
            
            # Extract port mappings
            port_mappings = _extract_port_mappings(container, host_ips)
            
            containers.append(
                {
                    "id": container.short_id,
                    "name": container.name.lstrip("/"),
                    "image": image_name,
                    "status": status,
                    "uptime": _compute_uptime(status, state),
                    "ports": port_mappings,
                }
            )
        
        containers.sort(key=lambda c: (0 if c["status"] == "running" else 1, c["name"]))
        total = len(containers)

        return {
            "available": True,
            "error": None,
            "containers": containers,
            "summary": {
                "total": total,
                "running": running_count,
                "stopped": total - running_count,
            },
            "host_ips": host_ips,
        }