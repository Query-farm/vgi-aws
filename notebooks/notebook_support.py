"""Disposable synthetic EC2 data and small presentation helpers."""

import logging
from pathlib import Path

import boto3
import matplotlib.pyplot as plt
import seaborn as sns
from IPython.display import Markdown, display
from moto.server import ThreadedMotoServer

# region, environment, state, instance type, owner. No captured AWS data.
FIXTURE = [
    ("us-east-1", "prod", "running", "t3.small", "platform"),
    ("us-east-1", "prod", "running", "t3.small", "platform"),
    ("us-east-1", "prod", "running", "m5.large", None),
    ("us-east-1", "prod", "stopped", "m5.large", "analytics"),
    ("us-east-1", "dev", "running", "t3.micro", None),
    ("us-east-1", "dev", "running", "t3.micro", None),
    ("us-east-1", "dev", "stopped", "t3.small", "lab"),
    ("eu-west-1", "prod", "running", "t3.small", "platform"),
    ("eu-west-1", "prod", "running", "m5.large", None),
    ("eu-west-1", "prod", "stopped", "m5.large", None),
    ("eu-west-1", "dev", "running", "t3.micro", "lab"),
    ("eu-west-1", "dev", "stopped", "t3.small", None),
]


def start_fixture() -> tuple[ThreadedMotoServer, str]:
    """Create the explicit fixture only in a fresh loopback Moto process."""
    logging.getLogger("werkzeug").setLevel(logging.ERROR)
    server = ThreadedMotoServer(ip_address="127.0.0.1", port=0, verbose=False)
    server.start()
    host, port = server.get_host_and_port()
    endpoint = f"http://{host}:{port}"
    clients = {}
    try:
        for region, environment, state, instance_type, owner in FIXTURE:
            if region not in clients:
                clients[region] = boto3.client(
                    "ec2",
                    region_name=region,
                    endpoint_url=endpoint,
                    aws_access_key_id="notebook-fixture",
                    aws_secret_access_key="notebook-fixture",
                )
            client = clients[region]
            tags = [{"Key": "Environment", "Value": environment}]
            if owner is not None:
                tags.append({"Key": "Owner", "Value": owner})
            response = client.run_instances(
                ImageId="ami-12345678",
                MinCount=1,
                MaxCount=1,
                InstanceType=instance_type,
                TagSpecifications=[{"ResourceType": "instance", "Tags": tags}],
            )
            if state == "stopped":
                client.stop_instances(InstanceIds=[response["Instances"][0]["InstanceId"]])
    except Exception:
        server.stop()
        raise
    finally:
        for client in clients.values():
            client.close()
    return server, endpoint


def theme() -> None:
    """Set readable shared plot defaults."""
    sns.set_theme(style="whitegrid", context="notebook", font="DejaVu Sans")
    plt.rcParams.update(
        {"figure.dpi": 130, "text.parse_math": False, "axes.spines.top": False, "axes.spines.right": False}
    )


def prose(text: str) -> None:
    """Display result-derived Markdown."""
    display(Markdown(text))


def finish(fig: plt.Figure, title: str, subtitle: str, filename: str) -> None:
    """Embed a chart and save a review copy."""
    fig.suptitle(title, x=0.09, y=0.98, ha="left", fontsize=18, weight="bold", color="#263e34")
    fig.text(0.09, 0.90, subtitle, fontsize=11, color="#52675a")
    fig.text(
        0.09,
        0.025,
        "Source: synthetic EC2 inventory · local Moto 5.1.17 · real vgi-aws through Haybarn / VGI",
        fontsize=9,
        color="#52675a",
    )
    fig.subplots_adjust(left=0.15, right=0.95, bottom=0.18, top=0.79)
    directory = Path("validation/charts")
    directory.mkdir(parents=True, exist_ok=True)
    fig.savefig(directory / filename, dpi=150)
    plt.show()
