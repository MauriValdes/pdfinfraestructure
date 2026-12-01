import assert from "node:assert/strict";
import { randomBytes } from "node:crypto";
import { spawnSync } from "node:child_process";
import { readFileSync } from "node:fs";
import { createServer } from "node:net";
import test from "node:test";
import { fileURLToPath } from "node:url";

const composeFile = fileURLToPath(
  new URL("./mongo_privileges/docker-compose.yml", import.meta.url),
);
let project;
const image = "mongo:8.0";
const imageDigest =
  "sha256:479e85ced54ffb8a40dade1dcde2da2a9ae858515b9415e9cc54bfb8f0575d01";
const rootUser = "stage6_bootstrap";
let fixturePort;
let credentials;

function composeEnvironment() {
  return {
    ...process.env,
    STAGE6_MONGO_PORT: String(fixturePort),
    STAGE6_BOOTSTRAP_PASSWORD: credentials.bootstrap,
    STAGE6_APP_PASSWORD: credentials.application,
    STAGE6_BACKUP_PASSWORD: credentials.backup,
    STAGE6_RESTORE_PASSWORD: credentials.restore,
    STAGE6_TEST_PASSWORD: credentials.testing,
  };
}

function redact(value, secrets = Object.values(credentials ?? {})) {
  const withCredentialsRemoved = String(value ?? "")
    .replace(/mongodb(?:\+srv)?:\/\/[^\s"'<>]+/gi, "mongodb://[REDACTED_URI]");
  return secrets.filter(Boolean).reduce(
    (text, secret) => text.replaceAll(secret, "[REDACTED]"),
    withCredentialsRemoved,
  );
}

function runProcess(file, args, {
  timeout = 30_000,
  env = process.env,
  cwd = process.cwd(),
  allowFailure = false,
  secrets = Object.values(credentials ?? {}),
} = {}) {
  const result = spawnSync(file, args, {
    encoding: "utf8",
    env,
    cwd,
    timeout,
    windowsHide: true,
    maxBuffer: 4 * 1024 * 1024,
  });
  const stdout = redact(result.stdout, secrets);
  const stderr = redact(result.stderr, secrets);
  if (result.error || (!allowFailure && result.status !== 0)) {
    const reason = result.error?.code === "ETIMEDOUT"
      ? `timed out after ${timeout}ms`
      : `exited with status ${String(result.status)}${result.error?.code ? ` (${result.error.code})` : ""}`;
    throw new Error(`${file.split(/[\\/]/).at(-1)} ${reason}\n${stderr}\n${stdout}`.trim());
  }
  return { ...result, stdout, stderr };
}

function docker(args, options = {}) {
  return runProcess("docker", args, {
    timeout: options.timeout ?? 30_000,
    env: options.env ?? (credentials ? composeEnvironment() : process.env),
    allowFailure: options.allowFailure ?? false,
  });
}

async function availableLoopbackPort() {
  const server = createServer();
  await new Promise((resolve, reject) => {
    server.once("error", reject);
    server.listen(0, "127.0.0.1", resolve);
  });
  const { port } = server.address();
  await new Promise((resolve, reject) => server.close((error) => error ? reject(error) : resolve()));
  return port;
}

function compose(args, options = {}) {
  return docker(
    ["compose", "-p", project, "-f", composeFile, ...args],
    { timeout: options.timeout ?? 30_000 },
  ).stdout.trim();
}

function mongoEval(username, password, script, { database = "admin" } = {}) {
  const result = docker(
    [
      "compose",
      "-p",
      project,
      "-f",
      composeFile,
      "exec",
      "-T",
      "mongo",
      "mongosh",
      "--quiet",
      "--username",
      username,
      "--password",
      password,
      "--authenticationDatabase",
      "admin",
      database,
      "--eval",
      script,
    ],
    { timeout: 15_000 },
  );
  return result.stdout.trim();
}

function parseAuthorizationProbe(output) {
  const marker = "__STAGE6_AUTH_PROBE__";
  const records = String(output)
    .split(/\r?\n/)
    .map((line) => {
      try {
        return JSON.parse(line);
      } catch {
        return null;
      }
    })
    .filter((record) => record?.marker === marker);
  assert.equal(records.length, 1, "expected exactly one structured MongoDB probe result");
  return records[0];
}

function assertMongoCode13(record) {
  assert.equal(record.kind, "mongo_error", "operation must fail at MongoDB");
  assert.equal(record.code, 13, "failure must carry MongoDB Unauthorized code 13");
}

function assertUnauthorized(username, password, script, database = "admin") {
  const marker = "__STAGE6_AUTH_PROBE__";
  const wrappedScript = `
    try {
      const value = (function () { ${script} })();
      if (value && value.ok === 0) {
        print(JSON.stringify({marker:${JSON.stringify(marker)},kind:"mongo_error",code:value.code,codeName:value.codeName}));
      } else {
        print(JSON.stringify({marker:${JSON.stringify(marker)},kind:"success"}));
      }
    } catch (error) {
      print(JSON.stringify({marker:${JSON.stringify(marker)},kind:"mongo_error",code:error.code,codeName:error.codeName,errorName:error.name}));
    }
  `;
  const result = docker(
    [
      "compose",
      "-p",
      project,
      "-f",
      composeFile,
      "exec",
      "-T",
      "mongo",
      "mongosh",
      "--quiet",
      "--username",
      username,
      "--password",
      password,
      "--authenticationDatabase",
      "admin",
      database,
      "--eval",
      wrappedScript,
    ],
    { timeout: 15_000 },
  );
  assertMongoCode13(parseAuthorizationProbe(result.stdout));
}

function inspectContainer() {
  const id = compose(["ps", "-q", "mongo"]);
  assert.match(id, /^[0-9a-f]{12,64}$/i, "expected exactly the fixture Mongo container");
  const [labelsRaw, mountsRaw, portsRaw, networksRaw, imageId, state] = docker(
    [
      "inspect",
      id,
      "--format",
      "{{json .Config.Labels}}|{{json .Mounts}}|{{json .NetworkSettings.Ports}}|{{json .NetworkSettings.Networks}}|{{.Image}}|{{.State.Status}}",
    ],
  ).stdout.trim().split("|");
  return {
    id,
    labels: JSON.parse(labelsRaw),
    mounts: JSON.parse(mountsRaw),
    ports: JSON.parse(portsRaw),
    networks: JSON.parse(networksRaw),
    imageId,
    state,
  };
}

function identityCheck() {
  const inventory = fixtureInventory();
  assert.equal(inventory.containers.length, 1, "expected only the fixture MongoDB container");
  assert.equal(inventory.containers[0].Config.Labels["com.docker.compose.service"], "mongo");
  assert.equal(inventory.networks.length, 1, "expected only the fixture network");
  assert.ok(
    inventory.volumes.some((volume) => volume.Name === `${project}_mongo_data`),
    "fixture data volume is missing",
  );
  assert.ok(
    inventory.volumes.some((volume) => volume.Name === `${project}_mongo_config`),
    "fixture config volume is missing",
  );
  const { id, labels, mounts, ports, networks, imageId, state } = inspectContainer();
  assert.equal(labels["com.docker.compose.project"], project);
  assert.equal(labels["com.docker.compose.service"], "mongo");
  assert.equal(state, "running");
  const selectedImageId = docker(["image", "inspect", image, "--format", "{{.Id}}"]).stdout.trim();
  assert.equal(selectedImageId, `sha256:${imageDigest.slice("sha256:".length)}`);
  assert.equal(imageId, selectedImageId);
  assert.ok(mounts.some((mount) => mount.Type === "volume" && mount.Destination === "/data/db"));
  const roleFixture = mounts.find(
    (mount) =>
      mount.Type === "bind" &&
      mount.Destination === "/docker-entrypoint-initdb.d/10-stage6-roles.js",
  );
  assert.ok(roleFixture, "fixture must mount the versioned role initializer");
  assert.equal(roleFixture.RW, false);
  assert.match(
    roleFixture.Source.replaceAll("\\", "/").toLowerCase(),
    /\/tests\/mongo_privileges\/init-roles\.js$/,
  );
  const volumes = mounts.filter((mount) => mount.Type === "volume");
  assert.deepEqual(
    volumes.map((mount) => mount.Destination).sort(),
    ["/data/configdb", "/data/db"],
  );
  assert.deepEqual(
    volumes.map((mount) => mount.Name).sort(),
    [`${project}_mongo_config`, `${project}_mongo_data`].sort(),
    "refusing operations unless both data volumes are owned by the fixture project",
  );
  assert.equal(mounts.length, 3, "refusing operations with unexpected host or volume mounts");
  assert.deepEqual(Object.keys(networks), [`${project}_default`]);
  const bindings = ports["27017/tcp"];
  assert.equal(bindings.length, 1);
  assert.equal(bindings[0].HostIp, "127.0.0.1");
  assert.equal(Number(bindings[0].HostPort), fixturePort);
  const version = mongoEval(
    rootUser,
    credentials.bootstrap,
    "const s=db.adminCommand({serverStatus:1}); print(JSON.stringify({version:db.version(),host:s.host,process:s.process}));",
  );
  const identity = JSON.parse(version.split(/\r?\n/).at(-1));
  assert.equal(identity.version, "8.0.38");
  return { id, mounts };
}

function runTool(command, args) {
  return docker(
    [
      "compose",
      "-p",
      project,
      "-f",
      composeFile,
      "run",
      "--rm",
      "--no-deps",
      "--entrypoint",
      command,
      "tools",
      ...args,
    ],
    { timeout: 60_000 },
  );
}

function dockerIds(args) {
  return docker(args).stdout.split(/\r?\n/).filter(Boolean);
}

function inspectDockerResources(kind, ids) {
  return ids.length ? JSON.parse(docker([kind, "inspect", ...ids]).stdout) : [];
}

function verifyNoProjectCollision() {
  assert.deepEqual(dockerIds(["ps", "-aq", "--filter", `label=com.docker.compose.project=${project}`]), []);
  assert.deepEqual(dockerIds(["network", "ls", "-q", "--filter", `label=com.docker.compose.project=${project}`]), []);
  assert.deepEqual(dockerIds(["volume", "ls", "-q", "--filter", `label=com.docker.compose.project=${project}`]), []);
  const expectedContainerNames = [`/${project}-mongo-1`];
  const allContainerNames = docker(["ps", "-aq", "--no-trunc"]).stdout
    .split(/\r?\n/)
    .filter(Boolean)
    .flatMap((id) => {
      const result = docker(["inspect", id, "--format", "{{.Name}}"]);
      return [result.stdout.trim()];
    });
  assert.ok(
    allContainerNames.every((name) => !name.startsWith(`/${project}-`)) &&
      expectedContainerNames.every((name) => !allContainerNames.includes(name)),
    "container name collision detected before startup",
  );
  for (const name of [`${project}_default`, `${project}_mongo_data`, `${project}_mongo_config`, `${project}_dump_data`]) {
    const kind = name.endsWith("_default") ? "network" : "volume";
    const existing = docker([kind, "ls", "-q", "--filter", `name=^${name}$`]).stdout.trim();
    assert.equal(existing, "", `${kind} name collision detected before startup`);
  }
}

function fixtureInventory() {
  const containerIds = dockerIds(["ps", "-aq", "--filter", `label=com.docker.compose.project=${project}`]);
  const containers = inspectDockerResources("container", containerIds);
  const networkIds = dockerIds(["network", "ls", "-q", "--filter", `label=com.docker.compose.project=${project}`]);
  const networks = inspectDockerResources("network", networkIds);
  const volumeIds = dockerIds(["volume", "ls", "-q", "--filter", `label=com.docker.compose.project=${project}`]);
  const volumes = inspectDockerResources("volume", volumeIds);
  validateFixtureInventory(project, { containers, networks, volumes });
  return { containers, networks, volumes };
}

function validateFixtureInventory(expectedProject, { containers, networks, volumes }) {
  const expectedVolumes = new Map([
    [`${expectedProject}_mongo_data`, "mongo_data"],
    [`${expectedProject}_mongo_config`, "mongo_config"],
    [`${expectedProject}_dump_data`, "dump_data"],
  ]);
  for (const container of containers) {
    const labels = container.Config.Labels ?? {};
    assert.equal(labels["com.docker.compose.project"], expectedProject, "unowned container in fixture inventory");
    assert.ok(["mongo", "tools"].includes(labels["com.docker.compose.service"]), "unknown fixture service");
    assert.ok(container.Name.startsWith(`/${expectedProject}-`), "container name is outside the unique project");
  }
  for (const network of networks) {
    assert.equal(network.Name, `${expectedProject}_default`);
    assert.equal(network.Labels["com.docker.compose.project"], expectedProject);
  }
  for (const volume of volumes) {
    assert.equal(expectedVolumes.get(volume.Name), volume.Labels["com.docker.compose.volume"]);
    assert.equal(volume.Labels["com.docker.compose.project"], expectedProject);
  }
  return true;
}

function cleanupFixtureResources() {
  // Validate the entire inventory before removing any resource.
  const initial = fixtureInventory();
  for (const container of initial.containers) {
    docker(["rm", "-f", container.Id], { timeout: 30_000 });
  }
  const afterContainers = fixtureInventory();
  assert.equal(afterContainers.containers.length, 0, "container appeared during fixture cleanup");

  for (const network of afterContainers.networks) {
    const current = inspectDockerResources("network", [network.Id])[0];
    assert.equal(current.Labels["com.docker.compose.project"], project);
    assert.equal(Object.keys(current.Containers ?? {}).length, 0, "refusing to remove a network with attached containers");
    docker(["network", "rm", current.Id]);
  }
  for (const volume of afterContainers.volumes) {
    const current = inspectDockerResources("volume", [volume.Name])[0];
    assert.equal(current.Labels["com.docker.compose.project"], project);
    const mounted = dockerIds(["ps", "-aq", "--filter", `volume=${current.Name}`]);
    assert.deepEqual(mounted, [], "refusing to remove a volume attached to any container");
    docker(["volume", "rm", current.Name]);
  }
}

async function runFixtureLifecycle(preflight, start, action, cleanup) {
  let primaryError;
  let mayOwnResources = false;
  try {
    await preflight();
    mayOwnResources = true;
    await start();
    return await action();
  } catch (error) {
    primaryError = error;
    throw error;
  } finally {
    if (mayOwnResources) {
      try {
        await cleanup();
      } catch (cleanupError) {
        const safeCleanupMessage = redact(cleanupError?.message ?? cleanupError);
        if (primaryError !== undefined && primaryError instanceof Error) {
          primaryError.message += `\nFixture cleanup also failed; owned resources may remain:\n${safeCleanupMessage}`;
        } else if (primaryError !== undefined) {
          throw new Error(
            `Primary failure: ${String(primaryError)}\nFixture cleanup also failed; owned resources may remain:\n${safeCleanupMessage}`,
          );
        } else {
          throw new Error(`Fixture cleanup failed:\n${safeCleanupMessage}`);
        }
      }
    }
  }
}

function effectivePrivileges(user) {
  const output = mongoEval(
    rootUser,
    credentials.bootstrap,
    `const result=db.getSiblingDB("admin").runCommand({usersInfo:[{user:"${user}",db:"admin"}],showPrivileges:true});
     assert.equal(result.users.length,1);
     print(JSON.stringify(result.users[0]));`,
  );
  const record = JSON.parse(output.split(/\r?\n/).at(-1));
  return {
    roles: record.inheritedRoles.map(({ role }) => role).sort(),
    privileges: record.inheritedPrivileges
      .flatMap(({ resource, actions }) =>
        actions.map((action) => `${resource.db}/${resource.collection}:${action}`),
      )
      .sort(),
  };
}

test("authorization probe accepts only structured MongoDB code 13", () => {
  const marker = "__STAGE6_AUTH_PROBE__";
  const denied = parseAuthorizationProbe(
    JSON.stringify({ marker, kind: "mongo_error", code: 13, codeName: "Unauthorized" }),
  );
  assert.doesNotThrow(() => assertMongoCode13(denied));
  for (const record of [
    { marker, kind: "success" },
    { marker, kind: "mongo_error", code: 18, codeName: "AuthenticationFailed" },
    { marker, kind: "mongo_error", code: 11000, codeName: "DuplicateKey" },
    { marker, kind: "mongo_error", code: undefined, errorName: "TypeError" },
  ]) {
    assert.throws(() => assertMongoCode13(record));
  }
  assert.throws(() => parseAuthorizationProbe("connection refused"));
});

test("subprocess diagnostics redact passwords and MongoDB URIs and enforce timeouts", () => {
  const secret = "fixture-secret-for-redaction-test";
  const diagnostic = `pwd=${secret} uri=mongodb://user:${secret}@mongo:27017/admin?authSource=admin`;
  assert.throws(
    () =>
      runProcess(
        process.execPath,
        ["-e", `console.error(${JSON.stringify(diagnostic)});process.exit(9)`],
        { timeout: 5_000, env: process.env, secrets: [secret] },
      ),
    (error) => {
      assert.doesNotMatch(error.message, new RegExp(secret));
      assert.doesNotMatch(error.message, /user:.*@mongo/);
      assert.match(error.message, /\[REDACTED_URI\]/);
      return true;
    },
  );
  assert.throws(
    () => runProcess(process.execPath, ["-e", "setTimeout(()=>{},10000)"], { timeout: 50 }),
    /timed out after 50ms/,
  );
});

test("fixture lifecycle cleans partial startup and preserves the primary error", async () => {
  let cleanupCalled = false;
  const startupError = new Error("simulated partial startup failure");
  await assert.rejects(
    runFixtureLifecycle(
      async () => {},
      async () => {
        throw startupError;
      },
      async () => assert.fail("action must not run after startup failure"),
      async () => {
        cleanupCalled = true;
        throw new Error("cleanup diagnostic mongodb://user:secret@host/db");
      },
    ),
    (error) => {
      assert.equal(error, startupError);
      assert.match(error.message, /simulated partial startup failure/);
      assert.match(error.message, /cleanup also failed/i);
      assert.doesNotMatch(error.message, /user:secret@host/);
      return true;
    },
  );
  assert.equal(cleanupCalled, true);

  let collisionCleanupCalled = false;
  await assert.rejects(
    runFixtureLifecycle(
      async () => {
        throw new Error("collision detected before startup");
      },
      async () => assert.fail("startup must not run after collision"),
      async () => assert.fail("action must not run after collision"),
      async () => {
        collisionCleanupCalled = true;
      },
    ),
    /collision detected before startup/,
  );
  assert.equal(collisionCleanupCalled, false);

  await assert.rejects(
    runFixtureLifecycle(
      async () => {},
      async () => {},
      async () => "done",
      async () => {
        throw new Error("cleanup-only failure");
      },
    ),
    /cleanup-only failure/,
  );
});

test("fixture ownership validation rejects resources outside the unique project", () => {
  const expectedProject = "stage6-test-project";
  const valid = {
    containers: [{
      Name: `/${expectedProject}-mongo-1`,
      Config: { Labels: { "com.docker.compose.project": expectedProject, "com.docker.compose.service": "mongo" } },
    }],
    networks: [{
      Name: `${expectedProject}_default`,
      Labels: { "com.docker.compose.project": expectedProject },
    }],
    volumes: [{
      Name: `${expectedProject}_mongo_data`,
      Labels: { "com.docker.compose.project": expectedProject, "com.docker.compose.volume": "mongo_data" },
    }],
  };
  assert.doesNotThrow(() => validateFixtureInventory(expectedProject, valid));
  assert.throws(
    () => validateFixtureInventory(expectedProject, {
      ...valid,
      volumes: [{
        Name: "other-project_mongo_data",
        Labels: { "com.docker.compose.project": "other-project", "com.docker.compose.volume": "mongo_data" },
      }],
    }),
  );
  assert.throws(
    () => validateFixtureInventory(expectedProject, {
      ...valid,
      containers: [{
        Name: "/foreign-mongo",
        Config: { Labels: { "com.docker.compose.project": "foreign", "com.docker.compose.service": "mongo" } },
      }],
    }),
  );
});

test("least-privilege MongoDB roles on isolated MongoDB 8.0", { timeout: 240_000 }, async () => {
  fixturePort = await availableLoopbackPort();
  project = `stage6-mongo-priv-${process.pid}-${randomBytes(6).toString("hex")}`;
  credentials = Object.fromEntries(
    ["bootstrap", "application", "backup", "restore", "testing"].map((name) => [
      name,
      randomBytes(32).toString("base64url"),
    ]),
  );
  await runFixtureLifecycle(
    async () => verifyNoProjectCollision(),
    async () => compose(["up", "-d", "--wait", "mongo"], { timeout: 120_000 }),
    async () => {
    identityCheck();
    const roleSpec = JSON.parse(
      readFileSync(new URL("./mongo_privileges/roles.json", import.meta.url), "utf8"),
    );
    assert.equal(roleSpec.version, 1);
    const testPrivileges = roleSpec.identities.application.privileges.map((privilege) => ({
      ...privilege,
      resource: { ...privilege.resource, db: "pdf_database_test" },
    }));
    for (const [identity, username, expected] of [
      ["application", "pdf_ms3_app", roleSpec.identities.application.privileges],
      ["backup", "pdf_mongo_backup", roleSpec.identities.backup.privileges],
      ["restore", "pdf_mongo_restore", roleSpec.identities.restore.privileges],
      ["testing", "pdf_ms3_test", testPrivileges],
    ]) {
      const effective = effectivePrivileges(username);
      const expectedActions = expected
        .flatMap(({ resource, actions }) =>
          actions.map((action) => `${resource.db}/${resource.collection}:${action}`),
        )
        .sort();
      assert.deepEqual(effective.privileges, expectedActions, `${identity} effective grants must match the matrix exactly`);
      assert.ok(!effective.roles.includes("readWrite"), `${identity} must not inherit built-in readWrite`);
      assert.ok(!effective.roles.includes("root"), `${identity} must not inherit root`);
    }

    // Application positive: indexes, conditional writes, CRUD, upload/download/delete namespaces.
    mongoEval(
      "pdf_ms3_app",
      credentials.application,
      `const d=db.getSiblingDB("pdf_database_dev");
       const c=d.processed_pdfs;
       c.createIndex({checksum:1},{name:"checksum_unique",unique:true});
       c.createIndex({status:1,next_retry_at:1,created_at:1},{name:"pending_jobs_idx"});
       c.createIndex({status:1,lease_until:1},{name:"expired_leases_idx"});
       const id=ObjectId();
       assert.equal(c.insertOne({_id:id,checksum:"stage6-synthetic",status:"uploading",fencing_token:0}).acknowledged, true);
       assert.equal(c.updateOne({_id:id,status:"uploading"},{$set:{status:"pending"},$inc:{fencing_token:1}}).matchedCount, 1);
        assert.equal(c.find({_id:id,status:"pending"}).count(), 1);
        assert.equal(c.deleteOne({_id:id}).deletedCount, 1);
        const uploadId=ObjectId(), now=new Date();
        assert.equal(c.insertOne({_id:uploadId,checksum:"stage6-expired-upload",status:"uploading",upload_lease_until:new Date(now.getTime()-60000),upload_owner_id:"stale-owner",upload_fencing_token:"old-token"}).acknowledged,true);
        const recovered=c.findOneAndUpdate(
          {_id:uploadId,status:"uploading",upload_lease_until:{$lt:now}},
          {$set:{upload_owner_id:"reconciler-fixture",upload_fencing_token:"new-token",upload_lease_until:new Date(now.getTime()+60000)}},
          {returnDocument:"after"}
        );
        assert.equal(recovered.upload_fencing_token,"new-token");
        const leaseId=ObjectId();
        assert.equal(c.insertOne({_id:leaseId,checksum:"stage6-expired-processing",status:"processing",lease_until:new Date(now.getTime()-60000),fencing_token:4}).acknowledged,true);
        const claimed=c.findOneAndUpdate(
          {_id:leaseId,status:"processing",lease_until:{$lte:now}},
          {$set:{worker_id:"stage6-worker-fixture",lease_until:new Date(now.getTime()+60000)},$inc:{fencing_token:1}},
          {returnDocument:"after"}
        );
        assert.equal(claimed.fencing_token,5);
        assert.equal(c.insertOne({_id:ObjectId(),checksum:"stage6-backup-fixture",status:"completed"}).acknowledged,true);
        print("APPLICATION_POSITIVE_OK");`,
    );

    // Real GridFS driver upload, read, and delete with the application identity.
    const pythonScript = `
import os
from bson import ObjectId
from gridfs import GridFSBucket
from pymongo import MongoClient
uri = os.environ["STAGE6_MONGO_URI"]
client = MongoClient(uri, serverSelectionTimeoutMS=5000)
db = client.pdf_database_dev
bucket = GridFSBucket(db)
payload = b"%PDF-1.7\\\\n% stage6 synthetic GridFS fixture\\\\n"
file_id = ObjectId()
bucket.upload_from_stream_with_id(file_id, "stage6-synthetic.pdf", payload, metadata={"source":"stage6-test"})
assert bucket.open_download_stream(file_id).read() == payload
bucket.delete(file_id)
assert db["fs.files"].count_documents({"_id":file_id}) == 0
assert db["fs.chunks"].count_documents({"files_id":file_id}) == 0
preserved_id = ObjectId("66b000000000000000000002")
bucket.upload_from_stream_with_id(preserved_id, "stage6-backup-fixture.pdf", payload, metadata={"source":"stage6-backup-test"})
assert bucket.open_download_stream(preserved_id).read() == payload
print("GRIDFS_DRIVER_OK")
client.close()
`;
    const encoded = Buffer.from(pythonScript, "utf8").toString("base64");
    const python = runProcess(
      "uv",
      [
        "run",
        "--project",
        "../pdfcrudservice",
        "python",
        "-c",
        `import base64;exec(base64.b64decode("${encoded}"))`,
      ],
      {
        cwd: fileURLToPath(new URL("../", import.meta.url)),
        timeout: 30_000,
        env: {
          ...composeEnvironment(),
          STAGE6_MONGO_URI: `mongodb://pdf_ms3_app:${credentials.application}@127.0.0.1:${fixturePort}/pdf_database_dev?authSource=admin`,
        },
      },
    );
    assert.match(python.stdout, /GRIDFS_DRIVER_OK/);

    // Namespace denial must be MongoDB authorization, not missing networking.
    assertUnauthorized(
      "pdf_ms3_app",
      credentials.application,
      'db.getSiblingDB("admin").runCommand({find:"system.version",filter:{}})',
      "admin",
    );
    assertUnauthorized(
      "pdf_ms3_app",
      credentials.application,
      'db.getSiblingDB("pdf_database_dev").dropDatabase()',
      "admin",
    );
    assertUnauthorized(
      "pdf_ms3_app",
      credentials.application,
      'db.getSiblingDB("pdf_database_dev").runCommand({drop:"processed_pdfs"})',
      "admin",
    );
    assertUnauthorized(
      "pdf_ms3_app",
      credentials.application,
      'db.getSiblingDB("admin").runCommand({createUser:"stage6_forbidden",pwd:"synthetic",roles:[]})',
      "admin",
    );
    assertUnauthorized(
      "pdf_ms3_app",
      credentials.application,
      'db.getSiblingDB("pdf_database_test").runCommand({find:"processed_pdfs",filter:{}})',
      "admin",
    );

    // Backup positive: actual mongodump using the dedicated read-only identity.
    const backupUri =
      `mongodb://pdf_mongo_backup:${credentials.backup}@mongo:27017/pdf_database_dev?authSource=admin`;
    runTool("mongodump", [
      `--uri=${backupUri}`,
      "--archive=/artifacts/stage6.archive.gz",
      "--gzip",
      "--quiet",
    ]);
    assertUnauthorized(
      "pdf_mongo_backup",
      credentials.backup,
      'db.getSiblingDB("pdf_database_dev").processed_pdfs.insertOne({checksum:"backup-must-not-write"})',
      "admin",
    );
    assertUnauthorized(
      "pdf_mongo_backup",
      credentials.backup,
      'db.getSiblingDB("admin").runCommand({dropDatabase:1})',
      "admin",
    );
    assertUnauthorized(
      "pdf_mongo_backup",
      credentials.backup,
      'db.getSiblingDB("pdf_database_test").runCommand({find:"processed_pdfs",filter:{}})',
      "admin",
    );

    // Restore positive: actual mongorestore mapped into a dedicated isolated database.
    const restoreUri =
      `mongodb://pdf_mongo_restore:${credentials.restore}@mongo:27017/?authSource=admin`;
    const restoreArgs = [
      `--uri=${restoreUri}`,
      "--nsFrom=pdf_database_dev.*",
      "--nsTo=stage6_restore.*",
      "--drop",
      "--archive=/artifacts/stage6.archive.gz",
      "--gzip",
      "--stopOnError",
      "--quiet",
    ];
    mongoEval(
      rootUser,
      credentials.bootstrap,
      'assert.equal(db.getSiblingDB("stage6_restore").getCollectionNames().length,0); print("RESTORE_TARGET_INITIALLY_EMPTY");',
    );
    identityCheck();
    runTool("mongorestore", restoreArgs);
    mongoEval(
      rootUser,
      credentials.bootstrap,
      'const d=db.getSiblingDB("stage6_restore"); assert(d.getCollectionNames().includes("processed_pdfs")); assert.equal(d.processed_pdfs.countDocuments({checksum:"stage6-backup-fixture"}),1); assert.equal(d.getCollection("fs.files").countDocuments({_id:ObjectId("66b000000000000000000002")}),1); assert.equal(d.getCollection("fs.chunks").countDocuments({files_id:ObjectId("66b000000000000000000002")}),1); print("RESTORE_VERIFY_OK");',
    );
    // Repeating --drop against populated target proves restore's dropCollection grant.
    identityCheck();
    runTool("mongorestore", restoreArgs);
    mongoEval(
      rootUser,
      credentials.bootstrap,
      'const d=db.getSiblingDB("stage6_restore"); assert.equal(d.processed_pdfs.countDocuments({checksum:"stage6-backup-fixture"}),1); assert.equal(d.getCollection("fs.files").countDocuments({_id:ObjectId("66b000000000000000000002")}),1); print("RESTORE_DROP_VERIFY_OK");',
    );
    assertUnauthorized(
      "pdf_mongo_restore",
      credentials.restore,
      'db.getSiblingDB("pdf_database_dev").processed_pdfs.insertOne({checksum:"restore-outside-target"})',
      "admin",
    );
    assertUnauthorized(
      "pdf_mongo_restore",
      credentials.restore,
      'db.getSiblingDB("stage6_restore").dropDatabase()',
      "admin",
    );
    assertUnauthorized(
      "pdf_mongo_restore",
      credentials.restore,
      'db.getSiblingDB("stage6_restore").runCommand({find:"processed_pdfs",filter:{}})',
      "admin",
    );
    assertUnauthorized(
      "pdf_mongo_restore",
      credentials.restore,
      'db.getSiblingDB("stage6_restore").processed_pdfs.updateOne({checksum:"stage6-backup-fixture"},{$set:{status:"changed"}})',
      "admin",
    );
    assertUnauthorized(
      "pdf_mongo_restore",
      credentials.restore,
      'db.getSiblingDB("stage6_restore").processed_pdfs.deleteOne({checksum:"stage6-backup-fixture"})',
      "admin",
    );
    assertUnauthorized(
      "pdf_mongo_restore",
      credentials.restore,
      'db.getSiblingDB("stage6_restore").runCommand({create:"unrelated_collection"})',
      "admin",
    );
    assertUnauthorized(
      "pdf_mongo_restore",
      credentials.restore,
      'db.getSiblingDB("stage6_restore").runCommand({drop:"unrelated_collection"})',
      "admin",
    );
    assertUnauthorized(
      "pdf_mongo_restore",
      credentials.restore,
      'db.getSiblingDB("admin").runCommand({createUser:"stage6_restore_forbidden",pwd:"synthetic",roles:[]})',
      "admin",
    );

    // Testing identity has same CRUD capabilities, but only on its exclusive database.
    mongoEval(
      "pdf_ms3_test",
      credentials.testing,
      'const d=db.getSiblingDB("pdf_database_test"); d.processed_pdfs.createIndex({checksum:1},{name:"test_checksum_unique",unique:true}); assert.equal(d.processed_pdfs.insertOne({checksum:"isolated-test"}).acknowledged,true); assert.equal(d.processed_pdfs.find({checksum:"isolated-test"}).count(),1); print("TESTING_POSITIVE_OK");',
    );
    assertUnauthorized(
      "pdf_ms3_test",
      credentials.testing,
      'db.getSiblingDB("pdf_database_dev").runCommand({find:"processed_pdfs",filter:{}})',
      "admin",
    );
    assertUnauthorized(
      "pdf_ms3_test",
      credentials.testing,
      'db.getSiblingDB("admin").runCommand({dropDatabase:1})',
      "admin",
    );
    assertUnauthorized(
      "pdf_ms3_test",
      credentials.testing,
      'db.getSiblingDB("pdf_database_test").dropDatabase()',
      "admin",
    );

    // Bootstrap remains the only identity with user/role administration.
    for (const [username, password] of [
      ["pdf_ms3_app", credentials.application],
      ["pdf_mongo_backup", credentials.backup],
      ["pdf_mongo_restore", credentials.restore],
      ["pdf_ms3_test", credentials.testing],
    ]) {
      assertUnauthorized(
        username,
        password,
        'db.getSiblingDB("admin").runCommand({createRole:"stage6_forbidden_role",roles:[],privileges:[]})',
        "admin",
      );
    }

    assert.match(
      readFileSync(new URL("./mongo_privileges/roles.json", import.meta.url), "utf8"),
      /"dropDatabase"/,
    );
    assert.equal(identityCheck().mounts.filter((mount) => mount.Type === "volume").length, 2);
    },
    async () => cleanupFixtureResources(),
  );
});
