import type { Client } from "@connectrpc/connect";
import type { SampleMetadata } from "@/models/sample-metadata";
import type {
  ReadsFile,
  ReadsPort,
  ReferenceFile,
  ReferenceGenomePort,
} from "../../ports";
import {
  type RangedBytes,
  type RangedRead,
  rangedBytes,
} from "../../ranged-read";
import type { DatasetStorageTemplate } from "./config";
import { SAMPLE_METADATA_DEADLINE_MS, typed } from "./sample-metadata";
import {
  DESCRIBE_DEADLINE_MS,
  type ObjectStorage,
  storedFile,
} from "./stored-file";

// The live reads adapters. A sample's aligned reads: the sample metadata service says where the two
// files lie, the location is pinned to the dataset storage of the Project, and the web service
// reads the object from there itself. The reference genome: a fixed pair of objects in the
// resources bucket.

export class LiveReads implements ReadsPort {
  constructor(
    private readonly client: Client<typeof SampleMetadata>,
    private readonly storage: ObjectStorage,
    private readonly datasetStorage: DatasetStorageTemplate,
    private readonly deadlineMs: number = SAMPLE_METADATA_DEADLINE_MS,
    private readonly describeDeadlineMs: number = DESCRIBE_DEADLINE_MS,
  ) {}

  async readSampleReads(
    sample: { projectId: string; familyId: string; sampleId: string },
    file: ReadsFile,
    read: RangedRead,
  ): Promise<RangedBytes> {
    let located: { readsUri: string; indexUri: string };
    try {
      located = await this.client.resolveProjectSampleReads(sample, {
        signal: read.signal,
        timeoutMs: this.deadlineMs,
      });
    } catch (error) {
      throw typed(error, read.signal);
    }
    const name = `${sample.sampleId}${file === "reads" ? ".cram" : ".cram.crai"}`;
    const bucket = this.datasetStorage.bucketOf(sample.projectId);
    const object = datasetObject(
      file === "reads" ? located.readsUri : located.indexUri,
      bucket,
      name,
    );
    return rangedBytes(
      await storedFile(this.storage, bucket, object, name, {
        signal: read.signal,
        deadlineMs: this.describeDeadlineMs,
      }),
      read,
    );
  }
}

/** Whether an object's name is a path of plain segments: none empty, `.` or `..`. The storage
 *  client puts the name into the path of a URL, and whatever resolved `.` and `..` there would read
 *  an object other than the one that was checked, in the worst case one of another bucket. */
function hasPlainSegments(objectName: string): boolean {
  return objectName
    .split("/")
    .every((segment) => segment !== "" && segment !== "." && segment !== "..");
}

/** The name of the object at a storage location, which has to lie in the dataset storage of the
 *  Project: a fault in the registry or in the service must not name an object in another Project's
 *  storage, or in any other bucket the web account reads, so a location outside `bucket`, or one
 *  whose object name could leave it in a URL, is refused before storage is asked for anything. The
 *  refusal is logged, so it names the file asked for and the storage it has to lie in, which is the
 *  deployment's configuration, and never the location the registry gave. */
function datasetObject(
  storageUri: string,
  bucket: string,
  fileName: string,
): string {
  // `FileLocation.storage_uri`: nothing is percent-encoded, and everything after the storage's
  // slash is the object's name.
  const prefix = `gs://${bucket}/`;
  if (!storageUri.startsWith(prefix)) {
    throw new Error(
      `the sample metadata service placed ${fileName} outside the Project's dataset storage, ${bucket}`,
    );
  }
  const object = storageUri.slice(prefix.length);
  if (!hasPlainSegments(object)) {
    throw new Error(
      `the sample metadata service placed ${fileName} in ${bucket} at an object name with an empty, "." or ".." segment`,
    );
  }
  return object;
}

// As BROAD_HG38 names them (themis/services/sandbox_worker/reference_genome.py).
const REFERENCE_OBJECTS: Readonly<Record<ReferenceFile, string>> = {
  sequence: "reference/broad/hg38_v0/genome.fa",
  index: "reference/broad/hg38_v0/genome.fa.fai",
};

export class LiveReferenceGenome implements ReferenceGenomePort {
  constructor(
    private readonly storage: ObjectStorage,
    private readonly resourcesBucket: string,
    private readonly describeDeadlineMs: number = DESCRIBE_DEADLINE_MS,
  ) {}

  async readReference(
    file: ReferenceFile,
    read: RangedRead,
  ): Promise<RangedBytes> {
    const object = REFERENCE_OBJECTS[file];
    return rangedBytes(
      await storedFile(
        this.storage,
        this.resourcesBucket,
        object,
        `the reference genome's ${object.slice(object.lastIndexOf("/") + 1)}`,
        { signal: read.signal, deadlineMs: this.describeDeadlineMs },
      ),
      read,
    );
  }
}
