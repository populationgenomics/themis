"""The session store: the Cloud Run gRPC deployment of the `SessionStore` interface (docs/design/session-store.md).

A runtime SA, its Cloud SQL IAM login, and an internal-ingress HTTP/2 gRPC service over the tables of the
`session_store` schema. The login is the one role with rights on those tables; a migration grants them to it by
name, so the login has to exist before that migration runs (docs/design/migrations.md). A deploy rolls the service
before it applies the migrations, so on the deploy that first brings the tables the service's calls fail until
the migration step has run.

The service resolves each call's session through the auth service at `THEMIS_AUTH_URL` and checks the audience
of every caller's ID token against the URL `cloud_run.service_url` builds. Its callers are the web tier, the
sandbox job and the dispatcher, each over the services VPC; the invoker bindings are the program's
(`infra/__main__.py`), one per caller, and default-deny refuses any other. No operator backend fronts it.

It is also the one producer of wake-ups (`wake.py`): it creates a Cloud Tasks task on the queue
`THEMIS_SESSION_STORE_WAKE_QUEUE` names, addressed to the dispatcher at `THEMIS_DISPATCHER_URL` under the invoker
account `THEMIS_SESSION_STORE_WAKE_INVOKER_SA`. The grants to enqueue and to act as that account are the
program's, beside the queue and the account themselves.

The service scales to zero and bills CPU only while it handles a request. The sweep calls it every five minutes,
so with CPU always allocated, or with an instance kept warm, that call would keep it billed around the clock
(session-store.md, "The sweep"). `infra/tests/test_wake.py` holds both settings.
"""

from __future__ import annotations

import pulumi
import pulumi_gcp as gcp

from themis_infra import cloud_run, grants, services_network, sql

_SERVICE_NAME = 'themis-session-store'


def _env(name: str, value: pulumi.Input[str]) -> gcp.cloudrunv2.ServiceTemplateContainerEnvArgs:
    return gcp.cloudrunv2.ServiceTemplateContainerEnvArgs(name=name, value=value)


class SessionStoreService(pulumi.ComponentResource):
    """Cloud Run session store (internal ingress) over the `session_store` schema, and its Cloud SQL login.

    Attributes:
        service_account_email: The runtime SA's email: the `run.invoker` member on the auth service, the
            enqueuer on the wake-up queue, and the account that may act as the wake-up invoker.
        db_user: The runtime SA's Cloud SQL IAM login, `THEMIS_DB_USER` for the container and the
            `SESSION_STORE_DB_USER` the migrate runner receives.
        service_name: The Cloud Run service name, the subject of the program's invoker bindings.
        url: The service's `run.app` URL: what a caller dials, and the audience its ID token names. It resolves
            once Cloud Run reports serving the service at it and the services network's record answers its host.
    """

    def __init__(
        self,
        *,
        project: str,
        project_number: str,
        region: str,
        image: pulumi.Input[str],
        auth_url: pulumi.Input[str],
        services_net: services_network.ServicesNetwork,
        sql_instance: gcp.sql.DatabaseInstance,
        sql_connection_name: pulumi.Input[str],
        sql_database: pulumi.Input[str],
        wake_queue_path: pulumi.Input[str],
        wake_invoker_sa_email: pulumi.Input[str],
        dispatcher_url: str,
        trace_sample_ratio: float,
        max_instances: int,
        opts: pulumi.ResourceOptions | None = None,
    ) -> None:
        """Provision the runtime SA, its login and grants, and the service.

        Args:
            project: The GCP project.
            project_number: The project's numeric id, part of the service's built URL.
            region: The service's region.
            image: The container image.
            auth_url: The auth service's URL, where the service resolves each call's session.
            services_net: The network the service calls auth over and its callers dial it over.
            sql_instance: The Cloud SQL instance that holds the `session_store` schema.
            sql_connection_name: The instance's connection name, for the connector.
            sql_database: The application database.
            wake_queue_path: The resource name of the queue the service puts wake-ups on.
            wake_invoker_sa_email: The account a wake-up task calls the dispatcher as.
            dispatcher_url: The dispatcher's `run.app` URL, built from its name, which each wake-up task is
                addressed to. The service never dials it.
            trace_sample_ratio: The fraction of requests traced.
            max_instances: The instance cap; each instance pools its own Cloud SQL connections
                (themis/services/session_store/cloudsql.py).
            opts: Resource options (dependency wiring).
        """
        super().__init__('themis:infra:SessionStoreService', 'themis', None, opts)
        child = pulumi.ResourceOptions(parent=self)

        service_account = gcp.serviceaccount.Account(
            'themis-session-store-runtime',
            project=project,
            account_id='themis-session-store',
            display_name='Themis session store runtime',
            opts=child,
        )
        self.service_account_email = service_account.email
        member = grants.service_account(service_account.email)

        db_user = sql.iam_db_user(
            'themis-session-store',
            project=project,
            instance=sql_instance,
            service_account_email=service_account.email,
            opts=child,
        )
        self.db_user = db_user.name
        grants.DatabaseConnector('themis-session-store', member=member, project=project, opts=child)
        # The rpc metric each call records, and the service's spans.
        grants.ServiceTelemetry('themis-session-store', member=member, project=project, opts=child)

        url = cloud_run.service_url(name=_SERVICE_NAME, project_number=project_number, region=region)
        service = gcp.cloudrunv2.Service(
            'themis-session-store-service',
            project=project,
            name=_SERVICE_NAME,
            location=region,
            deletion_protection=False,
            # Internal only: admits a request only if it arrives over a same-project VPC, so each caller
            # attaches to the services network (services_network.py) and holds `run.invoker`.
            ingress='INGRESS_TRAFFIC_INTERNAL_ONLY',
            template=gcp.cloudrunv2.ServiceTemplateArgs(
                service_account=service_account.email,
                execution_environment=cloud_run.EXECUTION_ENVIRONMENT,
                scaling=gcp.cloudrunv2.ServiceTemplateScalingArgs(
                    min_instance_count=0, max_instance_count=max_instances
                ),
                # Direct VPC egress on the services network, private ranges only: the auth service is reached
                # over it, and Cloud SQL and the Cloud Tasks API off it (services_network.py).
                vpc_access=gcp.cloudrunv2.ServiceTemplateVpcAccessArgs(
                    network_interfaces=[
                        gcp.cloudrunv2.ServiceTemplateVpcAccessNetworkInterfaceArgs(
                            network=services_net.network, subnetwork=services_net.subnetwork
                        )
                    ],
                    egress='PRIVATE_RANGES_ONLY',
                ),
                containers=[
                    gcp.cloudrunv2.ServiceTemplateContainerArgs(
                        image=image,
                        resources=gcp.cloudrunv2.ServiceTemplateContainerResourcesArgs(
                            # A request holds a commit of up to 16 MiB as the message and again as its rows;
                            # 1Gi is a starting value with no measurement behind it.
                            limits={'cpu': '1', 'memory': '1Gi'},
                            # A set `resources` flips cpu_idle's default to false. The service runs nothing
                            # between requests, and the sweep's idle cost depends on request-billed CPU.
                            cpu_idle=True,
                            startup_cpu_boost=True,
                        ),
                        envs=[
                            _env('THEMIS_AUTHORIZER_BACKEND', 'http'),
                            _env('THEMIS_AUTH_URL', auth_url),
                            # completes a Caller's account id into the email the verifier yields
                            _env('THEMIS_GCP_PROJECT', project),
                            _env('THEMIS_ID_TOKEN_AUDIENCE', url),
                            _env('THEMIS_SESSION_STORE_BACKEND', 'live'),
                            _env('THEMIS_SQL_CONNECTION_NAME', sql_connection_name),
                            _env('THEMIS_SQL_DATABASE', sql_database),
                            _env('THEMIS_DB_USER', db_user.name),
                            # The wake-up trio: the service exits at its start without any one of them.
                            _env('THEMIS_SESSION_STORE_WAKE_QUEUE', wake_queue_path),
                            _env('THEMIS_DISPATCHER_URL', dispatcher_url),
                            _env('THEMIS_SESSION_STORE_WAKE_INVOKER_SA', wake_invoker_sa_email),
                            _env('THEMIS_TRACE_SAMPLE_RATIO', str(trace_sample_ratio)),
                        ],
                        # Serve gRPC: a named `h2c` port makes Cloud Run speak HTTP/2 cleartext to the
                        # container (TLS terminated at the ingress), and the startup probe checks the
                        # grpc.health.v1 service the server registers.
                        ports=gcp.cloudrunv2.ServiceTemplateContainerPortsArgs(name='h2c', container_port=8080),
                        startup_probe=cloud_run.grpc_startup_probe(8080),
                    )
                ],
            ),
            opts=child,
        )
        self.service_name = service.name
        self.url = services_net.internal_url(service, name=_SERVICE_NAME, url=url)
        self.register_outputs(
            {
                'service_account_email': self.service_account_email,
                'db_user': self.db_user,
                'service_name': self.service_name,
                'url': self.url,
            }
        )
