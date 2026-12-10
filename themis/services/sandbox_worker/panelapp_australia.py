"""The snapshot of PanelApp Australia that an execution reads as tables, one resource of the worker's reference data.

The gene-disease refresh job writes a snapshot of PanelApp Australia's panels to the resources bucket every week,
each under a prefix that its stamp names, and removes none (evidence-interfaces.md §"The refresh job also writes a
snapshot of PanelApp Australia"). The job and the worker take the object names and the stamp's form from one
module, `themis.reference_data.panelapp_australia_snapshot`, and the guest's SQL helper takes the guest paths from
it.

An execution reads one snapshot, the newest complete one that the bucket holds when the execution starts. The
worker tells a resource nothing about the session, so every session reads the same one, and a session that goes
on after a weekly refresh reads a newer snapshot than it read before.

A bucket without a snapshot is the deployment's fault for every session: no execution starts until the refresh job
has written a snapshot.

The snapshots are found with one listing of their manifests, since the job writes a manifest last and a prefix
without one is not a snapshot. The listing grows by a name a week, and a snapshot costs no request of its own
until one is picked. The three files of the picked snapshot have fixed guest paths without the stamp, and the
agent reads when the snapshot was taken from the manifest's `crawled_at`.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable, Sequence

from themis.reference_data import panelapp_australia_snapshot
from themis.services.sandbox_worker import file_checks, object_storage, reference_data

# The most snapshots the one listing takes, about nineteen years of weekly ones. A bucket that holds more fails
# every start until this module reads the snapshots another way, or some are removed.
SNAPSHOTS_LISTED = 1000

_logger = logging.getLogger(__name__)


def newest(stamps: Iterable[str]) -> str:
    """The stamp of the snapshot taken last, of the snapshots stamped `stamps`.

    Raises:
        ValueError: One of `stamps` is no stamp of a snapshot, or there is no stamp at all.
    """
    taken = {stamp: panelapp_australia_snapshot.parse_stamp(stamp) for stamp in stamps}
    if not taken:
        raise ValueError('no snapshot is stamped, so none is the newest')
    return max(taken, key=taken.__getitem__)


class PanelAppAustralia:
    """The snapshots of PanelApp Australia in the resources bucket, of which an execution reads the newest."""

    @property
    def id(self) -> str:
        """The name of the snapshot's guest directory."""
        return panelapp_australia_snapshot.DATASET

    @property
    def directory(self) -> str:
        """The directory of the resources bucket that the objects of every snapshot lie under."""
        return panelapp_australia_snapshot.DATASET

    def files(
        self, *, bucket: str, reads: object_storage.CloudStorage, deadline: float
    ) -> Sequence[reference_data.ReferenceFile]:
        """The three files of the newest snapshot the bucket holds.

        The snapshots are found by a listing, which asks for no page once `deadline` has passed
        (`reference_data.Resource`).

        Raises:
            reference_data.ReferenceFaultError: The bucket holds no snapshot, more snapshots than
                `SNAPSHOTS_LISTED`, or a manifest under a prefix that is no stamp.
            object_storage.StorageRefusedError: Storage refuses the worker's account.
            object_storage.StorageFaultError: Storage could not answer.
            TimeoutError: The listing was not done by `deadline`.
        """
        stamps = self._stamps(bucket=bucket, reads=reads, deadline=deadline)
        if not stamps:
            raise reference_data.ReferenceFaultError(
                f'the resources bucket holds no snapshot of reference data {self.id!r}: no object has a name of '
                f'the form {panelapp_australia_snapshot.MANIFESTS_GLOB}'
            )
        picked = newest(stamps)
        _logger.info('the guest reads the snapshot of PanelApp Australia stamped %s', picked)
        return tuple(
            reference_data.ReferenceFile(
                panelapp_australia_snapshot.object_name(picked, file_name),
                panelapp_australia_snapshot.guest_path(file_name),
            )
            for file_name in panelapp_australia_snapshot.file_names()
        )

    def _stamps(self, *, bucket: str, reads: object_storage.CloudStorage, deadline: float) -> list[str]:
        """The stamp of every snapshot `bucket` holds.

        Raises:
            reference_data.ReferenceFaultError: The bucket holds more snapshots than `SNAPSHOTS_LISTED`, or a
                manifest under a prefix that is no stamp.
            object_storage.StorageRefusedError: Storage refuses the worker's account.
            object_storage.StorageFaultError: Storage could not answer.
            TimeoutError: The listing was not done by `deadline`.
        """
        try:
            manifests = file_checks.listed(
                reads,
                bucket,
                prefix=panelapp_australia_snapshot.OBJECTS_PREFIX,
                glob=panelapp_australia_snapshot.MANIFESTS_GLOB,
                limit=SNAPSHOTS_LISTED,
                deadline=deadline,
            )
        except object_storage.ListingTooLongError as error:
            raise reference_data.ReferenceFaultError(
                f'the snapshots of reference data {self.id!r}, in the resources bucket, cannot be listed: {error}'
            ) from error
        stamps: list[str] = []
        for manifest in manifests:
            try:
                stamps.append(panelapp_australia_snapshot.stamp_of_manifest(manifest))
            except ValueError as error:
                raise reference_data.ReferenceFaultError(
                    f'{manifest} of reference data {self.id!r}, in the resources bucket, is the manifest of no '
                    f'snapshot: {error}'
                ) from error
        return stamps


SNAPSHOT = PanelAppAustralia()
