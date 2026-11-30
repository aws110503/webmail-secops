"""Gunicorn settings. Prometheus multiprocess mode is enabled via PROMETHEUS_MULTIPROC_DIR."""
import os

bind = os.getenv("BIND", "0.0.0.0:8000")
workers = int(os.getenv("WEB_CONCURRENCY", "3"))
threads = int(os.getenv("GUNICORN_THREADS", "4"))
timeout = 30
graceful_timeout = 20
accesslog = None          # access logs are produced by the app (JSON) and Nginx
errorlog = "-"
forwarded_allow_ips = "*"  # behind Nginx on the private Docker network
control_socket_disable = True  # Gunicorn 27 admin socket: unused, and the container FS is read-only


def on_starting(server):
    d = os.getenv("PROMETHEUS_MULTIPROC_DIR")
    if d:
        os.makedirs(d, exist_ok=True)
        for f in os.listdir(d):  # stale metrics from a previous run
            os.remove(os.path.join(d, f))


def child_exit(server, worker):
    if os.getenv("PROMETHEUS_MULTIPROC_DIR"):
        from prometheus_client import multiprocess
        multiprocess.mark_process_dead(worker.pid)
