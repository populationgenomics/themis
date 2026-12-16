"""The session store's identity in the database (docs/design/session-store.md).

A service account and its Cloud SQL IAM login. The login is the one role with rights on the tables of the
`session_store` schema; a migration grants them to it by name, so the login has to exist before that
migration runs (docs/design/migrations.md).
"""

from __future__ import annotations

import pulumi
import pulumi_gcp as gcp

from themis_infra import sql


class SessionStoreService(pulumi.ComponentResource):
    """The session store's service account and that account's Cloud SQL login.

    Attributes:
        service_account_email: The account's email.
        db_user: The account's Cloud SQL IAM login, which the migrate runner receives as
            `SESSION_STORE_DB_USER`.
    """

    def __init__(
        self,
        *,
        project: str,
        sql_instance: gcp.sql.DatabaseInstance,
        opts: pulumi.ResourceOptions | None = None,
    ) -> None:
        """Create the account and its login.

        Args:
            project: The GCP project.
            sql_instance: The Cloud SQL instance that holds the `session_store` schema.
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

        db_user = sql.iam_db_user(
            'themis-session-store',
            project=project,
            instance=sql_instance,
            service_account_email=service_account.email,
            opts=child,
        )
        self.db_user = db_user.name

        self.register_outputs({'service_account_email': self.service_account_email, 'db_user': self.db_user})
