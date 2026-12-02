import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import vm from "node:vm";

const source = readFileSync(
  new URL("../scripts/provision_mongo_users.js", import.meta.url),
  "utf8",
);
const matrix = JSON.parse(
  readFileSync(new URL("./mongo_privileges/roles.json", import.meta.url), "utf8"),
);
const validConfig = {
  databases: {
    application: "contract_app",
    testing: "contract_test",
    restore: "contract_restore",
  },
};

function runProvisioner({
  config = validConfig,
  roleMatrix = matrix,
  rootSession = true,
  passwords = Object.fromEntries(
    ["pdf_ms3_app", "pdf_mongo_backup", "pdf_mongo_restore", "pdf_ms3_test"].map(
      (username) => [username, `${username}-fixture-password-123`],
    ),
  ),
  configText,
  matrixText,
  initialUsers = [],
  initialRoles = [],
  failCreateUser = null,
} = {}) {
  const state = {
    output: [],
    mongoCalls: 0,
    users: structuredClone(initialUsers),
    roles: structuredClone(initialRoles),
    mutations: [],
  };
  let exitCode = null;
  const siblings = new Map();
  function sibling(databaseName) {
    if (siblings.has(databaseName)) return siblings.get(databaseName);
    const database = {
      runCommand(command) {
        if (command.connectionStatus === 1) {
          return {
            ok: 1,
            authInfo: {
              authenticatedUserRoles: rootSession
                ? [{ role: "root", db: "admin" }]
                : [{ role: "readWrite", db: "contract_app" }],
            },
          };
        }
        if (command.usersInfo?.forAllDBs === true) {
          return {
            ok: 1,
            users: state.users.map(({ db, user }) => ({ db, user })),
          };
        }
        throw new Error("unexpected command");
      },
      getUser(username) {
        const user = state.users.find(
          (entry) => entry.db === databaseName && entry.user === username,
        );
        if (!user) return null;
        if (user.circular) {
          const value = {};
          value.self = value;
          return value;
        }
        const directRoles = user.roles ?? [];
        const inheritedPrivileges = [];
        for (const direct of directRoles) {
          const role = state.roles.find(
            (entry) => entry.db === direct.db && entry.role === direct.role,
          );
          if (role) inheritedPrivileges.push(...role.privileges);
        }
        return {
          ...user,
          roles: directRoles,
          inheritedRoles: user.inheritedRoles ?? directRoles,
          inheritedPrivileges: user.inheritedPrivileges ?? inheritedPrivileges,
        };
      },
      getRole(roleName) {
        return state.roles.find(
          (entry) => entry.db === databaseName && entry.role === roleName,
        ) ?? null;
      },
      createRole(role) {
        state.mutations.push(`createRole:${databaseName}:${role.role}`);
        state.roles.push({
          ...structuredClone(role),
          db: databaseName,
          isBuiltin: false,
          inheritedRoles: [],
          inheritedPrivileges: structuredClone(role.privileges),
        });
        return { ok: 1 };
      },
      updateRole(roleName, update) {
        state.mutations.push(`updateRole:${databaseName}:${roleName}`);
        const role = state.roles.find(
          (entry) => entry.db === databaseName && entry.role === roleName,
        );
        Object.assign(role, structuredClone(update), {
          inheritedRoles: [],
          inheritedPrivileges: structuredClone(update.privileges),
        });
        return { ok: 1 };
      },
      createUser(user) {
        state.mutations.push(`createUser:${databaseName}:${user.user}`);
        if (failCreateUser === user.user) throw new Error("sensitive create failure");
        state.users.push({
          db: databaseName,
          ...structuredClone(user),
          inheritedRoles: structuredClone(user.roles),
        });
        return { ok: 1 };
      },
      updateUser(username, update) {
        state.mutations.push(`updateUser:${databaseName}:${username}`);
        const user = state.users.find(
          (entry) => entry.db === databaseName && entry.user === username,
        );
        Object.assign(user, structuredClone(update), {
          inheritedRoles: structuredClone(update.roles ?? user.roles),
        });
        return { ok: 1 };
      },
    };
    siblings.set(databaseName, database);
    return database;
  }
  const context = {
    process: {
      env: {
        PROVISION_MONGO_CONFIG_JSON: configText ?? JSON.stringify(config),
        PROVISION_MONGO_ROLE_MATRIX_JSON: matrixText ?? JSON.stringify(roleMatrix),
        PROVISION_MONGO_PASSWORDS_JSON: JSON.stringify(passwords),
      },
    },
    db: {
      getSiblingDB(databaseName) {
        state.mongoCalls += 1;
        return sibling(databaseName);
      },
    },
    print: (message) => state.output.push(message),
    passwordPrompt: () => "ephemeral-contract-password-123",
    quit: (code) => {
      exitCode = code;
    },
  };
  vm.runInNewContext(source, context);
  return { ...state, exitCode };
}

test("provisioner rejects invalid JSON before connecting or mutating", () => {
  const result = runProvisioner({ configText: "{invalid" });
  assert.equal(result.exitCode, 1);
  assert.equal(result.mongoCalls, 0);
  assert.match(result.output.join("\n"), /JSON válido/);
});

test("provisioner requires a verified bootstrap root session", () => {
  const result = runProvisioner({ rootSession: false });
  assert.equal(result.exitCode, 1);
  assert.equal(result.mongoCalls, 1);
  assert.match(result.output.join("\n"), /rol root en admin/);
});

test("provisioner rejects duplicate database namespaces before connecting", () => {
  const result = runProvisioner({
    config: {
      databases: {
        application: "shared",
        testing: "shared",
        restore: "restore_target",
      },
    },
  });
  assert.equal(result.exitCode, 1);
  assert.equal(result.mongoCalls, 0);
  assert.match(result.output.join("\n"), /bases de datos distintas/);
});

test("provisioner rejects unsafe actions in the contractual role matrix", () => {
  const invalidMatrix = structuredClone(matrix);
  invalidMatrix.identities.application.privileges[0].actions.push("dropDatabase");
  const result = runProvisioner({ roleMatrix: invalidMatrix });
  assert.equal(result.exitCode, 1);
  assert.equal(result.mongoCalls, 0);
  assert.match(result.output.join("\n"), /privilegios aprobados/);
});

test("provisioner rejects any privilege drift, including backup writes", () => {
  const altered = structuredClone(matrix);
  altered.identities.backup.privileges[1].actions.push("insert");
  const result = runProvisioner({ roleMatrix: altered });
  assert.equal(result.exitCode, 1);
  assert.equal(result.mutations.length, 0);
  assert.match(result.output.join("\n"), /privilegios aprobados/);
});

test("provisioner rejects duplicate collections in the approved privilege matrix", () => {
  const altered = structuredClone(matrix);
  altered.identities.application.privileges[2].resource.collection = "fs.files";
  const result = runProvisioner({ roleMatrix: altered });
  assert.equal(result.exitCode, 1);
  assert.equal(result.mongoCalls, 0);
  assert.equal(result.mutations.length, 0);
  assert.match(result.output.join("\n"), /privilegios aprobados/);
});

test("provisioner rejects missing collections in the approved privilege matrix", () => {
  const altered = structuredClone(matrix);
  altered.identities.application.privileges = altered.identities.application.privileges
    .filter(({ resource }) => resource.collection !== "fs.chunks");
  const result = runProvisioner({ roleMatrix: altered });
  assert.equal(result.exitCode, 1);
  assert.equal(result.mongoCalls, 0);
  assert.equal(result.mutations.length, 0);
  assert.match(result.output.join("\n"), /privilegios aprobados/);
});

test("provisioner rejects managed-role consumers on another database before mutation", () => {
  const result = runProvisioner({
    initialUsers: [{
      db: "unrelated_db",
      user: "unrelated_principal",
      roles: [],
      inheritedRoles: [{ role: matrix.identities.application.roleName, db: "contract_app" }],
    }],
  });
  assert.equal(result.exitCode, 1);
  assert.equal(result.mutations.length, 0);
  assert.match(result.output.join("\n"), /asignado a una identidad ajena/);
});

test("provisioner keeps earlier safe creations when later creation fails", () => {
  const secret = "safe-fixture-secret-123456";
  const result = runProvisioner({
    passwords: {
      pdf_ms3_app: secret,
      pdf_mongo_backup: "backup-fixture-secret-123456",
      pdf_mongo_restore: "restore-fixture-secret-123456",
      pdf_ms3_test: "testing-fixture-secret-123456",
    },
    failCreateUser: "pdf_ms3_test",
  });
  assert.equal(result.exitCode, 1);
  assert.ok(result.users.some((user) => user.user === "pdf_ms3_app"));
  assert.ok(!result.users.some((user) => user.user === "pdf_ms3_test"));
  assert.match(result.output.join("\n"), /cambios anteriores se conservaron/);
  assert.doesNotMatch(result.output.join("\n"), /sensitive create failure|safe-fixture-secret/);
});

test("provisioner redacts URI and injected secret from unexpected diagnostics", () => {
  const secret = "circular-fixture-secret-123456";
  const result = runProvisioner({
    passwords: {
      pdf_ms3_app: secret,
      pdf_mongo_backup: "backup-fixture-secret-123456",
      pdf_mongo_restore: "restore-fixture-secret-123456",
      pdf_ms3_test: "testing-fixture-secret-123456",
    },
    initialUsers: [{
      db: "contract_app",
      user: "pdf_ms3_app",
      roles: [],
      circular: true,
    }],
  });
  const output = result.output.join("\n");
  assert.equal(result.exitCode, 1);
  assert.doesNotMatch(output, new RegExp(secret));
  assert.doesNotMatch(output, /mongodb:\/\/injected:/);
});

test("provisioner rejects ambiguous and duplicate identity configuration", () => {
  const invalidMatrix = structuredClone(matrix);
  invalidMatrix.identities.testing.users = ["pdf_ms3_app"];
  const result = runProvisioner({ roleMatrix: invalidMatrix });
  assert.equal(result.exitCode, 1);
  assert.equal(result.mongoCalls, 0);
  assert.match(result.output.join("\n"), /únicos/);
});

test("provisioner diagnostics never expose injected credentials or MongoDB URIs", () => {
  const secret = "fixture-secret-never-print-this";
  const result = runProvisioner({
    passwords: { pdf_ms3_app: secret },
    configText: `{"databases":{"application":"same","testing":"same","restore":"target"},"uri":"mongodb://user:${secret}@host/db"}`,
  });
  const output = result.output.join("\n");
  assert.equal(result.exitCode, 1);
  assert.doesNotMatch(output, new RegExp(secret));
  assert.doesNotMatch(output, /mongodb:\/\/user:/);
});
