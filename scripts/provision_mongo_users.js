/*
 * Idempotent, non-destructive provisioning for the least-privilege MongoDB
 * identities. Run from mongosh as root in admin. Namespaces and policies come
 * from explicit PROVISION_MONGO_CONFIG_JSON and PROVISION_MONGO_ROLE_MATRIX_JSON
 * process environment values; passwords come from passwordPrompt() unless an
 * external secret manager supplies PROVISION_MONGO_PASSWORDS_JSON.
 *
 * Reserved role prefix: pdfinfra_. Roles with these names are managed by this
 * script and may be reconciled. Roles/users outside that namespace are never
 * modified. Existing passwords are not read or changed except for an explicit,
 * separately confirmed rotation request.
 */

class ProvisionError extends Error {}

function fail(message) {
  throw new ProvisionError(message);
}

const promptedSecrets = new Set();

function safeErrorMessage(error) {
  let message = String(error?.stack ?? error?.message ?? "Error inesperado").split("\n").slice(0, 5).join("\n");
  message = message.replace(/mongodb(?:\+srv)?:\/\/[^\s"'<>]+/gi, "[URI REDACTADA]");
  let passwords = {};
  try {
    passwords = JSON.parse(process.env?.PROVISION_MONGO_PASSWORDS_JSON ?? "{}");
  } catch (_error) {
    // Invalid secret JSON is reported as a configuration error elsewhere.
  }
  for (const secret of Object.values(passwords)) {
    if (typeof secret === "string" && secret.length > 0) {
      message = message.replaceAll(secret, "[SECRETO REDACTADO]");
    }
  }
  for (const secret of promptedSecrets) {
    if (secret.length > 0) message = message.replaceAll(secret, "[SECRETO REDACTADO]");
  }
  for (const key of ["STAGE6_BOOTSTRAP_PASSWORD", "MONGO_INITDB_ROOT_PASSWORD"]) {
    const secret = process.env?.[key];
    if (typeof secret === "string" && secret.length > 0) {
      message = message.replaceAll(secret, "[SECRETO REDACTADO]");
    }
  }
  return message.slice(0, 300);
}

function readJsonEnvironment(name, required = true) {
  const raw = process.env?.[name];
  if (raw === undefined || raw === "") {
    if (required) fail(`Falta la configuración requerida ${name}.`);
    return {};
  }
  try {
    return JSON.parse(raw);
  } catch (_error) {
    fail(`La configuración ${name} no contiene JSON válido.`);
  }
}

function normalize(value) {
  if (Array.isArray(value)) {
    return value
      .map(normalize)
      .sort((left, right) => JSON.stringify(left).localeCompare(JSON.stringify(right)));
  }
  if (value !== null && typeof value === "object") {
    return Object.fromEntries(
      Object.keys(value).sort().map((key) => [key, normalize(value[key])]),
    );
  }
  return value;
}

function sameStructure(actual, expected) {
  return JSON.stringify(normalize(actual)) === JSON.stringify(normalize(expected));
}

function any(items, predicate) {
  if (!Array.isArray(items)) return false;
  for (const item of items) if (predicate(item)) return true;
  return false;
}

function isIdentifier(value) {
  return typeof value === "string"
    && /^[A-Za-z][A-Za-z0-9_-]{0,62}$/.test(value);
}

function verifyBootstrapSession() {
  let result;
  try {
    result = db.getSiblingDB("admin").runCommand({
      connectionStatus: 1,
      showPrivileges: false,
    });
  } catch (_error) {
    fail("No se pudo verificar la sesión administrativa; no se modificó ninguna identidad.");
  }
  const roles = result?.authInfo?.authenticatedUserRoles;
  if (
    result?.ok !== 1
    || !Array.isArray(roles)
    || !any(roles, (role) => role.role === "root" && role.db === "admin")
  ) {
    fail("La sesión debe tener el rol root en admin; no se modificó ninguna identidad.");
  }
}

function buildAccounts(matrix, config) {
  if (matrix?.version !== 1 || !matrix.identities || !config?.databases) {
    fail("La matriz de roles o la configuración de namespaces no es compatible.");
  }
  if (
    config.users !== undefined
    && (config.users === null || typeof config.users !== "object" || Array.isArray(config.users))
  ) {
    fail("La configuración de identidades debe ser un objeto JSON.");
  }
  if (
    config.users
    && any(Object.keys(config.users), (kind) => ![
      "application", "async_processing", "backup", "restore",
      "restore_validation", "inspector", "testing",
    ].includes(kind))
  ) {
    fail("La configuración contiene una identidad no administrada.");
  }
  const databaseNames = {
    application: config.databases.application,
    async_processing: config.databases.async_processing,
    testing: config.databases.testing,
    restore: config.databases.restore,
    inspector: "admin",
  };
  for (const [kind, databaseName] of Object.entries(databaseNames)) {
    if (kind === "inspector") continue;
    if (!isIdentifier(databaseName) || ["admin", "local", "config"].includes(databaseName)) {
      fail(`Namespace inválido para la identidad ${kind}.`);
    }
  }
  if (new Set([
    databaseNames.application,
    databaseNames.testing,
    databaseNames.restore,
    databaseNames.async_processing,
  ]).size !== 4) {
    fail("Application, testing, async processing y restore requieren bases de datos distintas.");
  }

  const accounts = [];
  const definitions = [
    { kind: "application", database: databaseNames.application, source: "application" },
    { kind: "async_processing", database: databaseNames.async_processing, source: "async_processing" },
    { kind: "backup", database: databaseNames.application, source: "backup" },
    { kind: "restore", database: databaseNames.restore, source: "restore" },
    { kind: "restore_validation", database: databaseNames.restore, source: "restore_validation" },
    { kind: "inspector", database: databaseNames.inspector, source: "inspector" },
    { kind: "testing", database: databaseNames.testing, source: "application" },
  ];
  for (const definition of definitions) {
    const identity = matrix.identities[definition.kind];
    const sourceIdentity = matrix.identities[definition.source];
    const username = config.users?.[definition.kind] ?? identity?.users?.[0];
    const roleName = identity?.roleName;
    if (
      !identity
      || !Array.isArray(identity.users)
      || identity.users.length !== 1
      || !isIdentifier(username)
      || !isIdentifier(roleName)
      || !roleName.startsWith("pdfinfra_")
      || ["root", "readWrite", "read", "dbAdmin", "userAdmin", "backup", "restore"].includes(roleName)
    ) {
      fail(`Identidad o nombre de rol inválido para ${definition.kind}.`);
    }
    if (!Array.isArray(sourceIdentity?.privileges) || sourceIdentity.privileges.length === 0) {
      fail(`La matriz no define privilegios para ${definition.kind}.`);
    }

    const approvedPrivileges = {
      application: {
        processed_pdfs: { actions: ["find", "insert", "update", "remove", "createIndex"] },
        "fs.files": { actions: ["find", "insert", "remove", "createIndex"] },
        "fs.chunks": { actions: ["find", "insert", "remove", "createIndex"] },
      },
      async_processing: {
        processed_pdfs: { actions: ["find", "insert", "update", "remove", "createIndex"] },
        "fs.files": { actions: ["find", "insert", "remove", "createIndex"] },
        "fs.chunks": { actions: ["find", "insert", "remove", "createIndex"] },
      },
      backup: {
        "": { actions: ["listCollections"] },
        processed_pdfs: { actions: ["find", "listIndexes"] },
        "fs.files": { actions: ["find", "listIndexes"] },
        "fs.chunks": { actions: ["find", "listIndexes"] },
      },
      restore: {
        "": { actions: ["listCollections"] },
        processed_pdfs: { actions: ["insert", "createIndex", "createCollection", "dropCollection"] },
        "fs.files": { actions: ["insert", "createIndex", "createCollection", "dropCollection"] },
        "fs.chunks": { actions: ["insert", "createIndex", "createCollection", "dropCollection"] },
      },
      restore_validation: {
        "": { actions: ["listCollections"] },
        processed_pdfs: { actions: ["find", "listIndexes"] },
        "fs.files": { actions: ["find", "listIndexes"] },
        "fs.chunks": { actions: ["find", "listIndexes"] },
      },
      inspector: {
        cluster: { resource: { cluster: true }, actions: ["inprog"] },
      },
    }[definition.source];
    const collections = sourceIdentity.privileges.map(
      (privilege) => definition.source === "inspector"
        ? "cluster"
        : privilege?.resource?.collection,
    );
    const approvedCollections = Object.keys(approvedPrivileges);
    if (
      !Array.isArray(sourceIdentity?.privileges)
      || sourceIdentity.privileges.length !== approvedCollections.length
      || new Set(collections).size !== collections.length
      || collections.some((collection) => !approvedCollections.includes(collection))
    ) {
      fail(`La matriz no coincide con los privilegios aprobados para ${definition.kind}.`);
    }
    for (const privilege of sourceIdentity.privileges) {
      const collection = privilege?.resource?.collection;
      const privilegeKey = definition.source === "inspector" ? "cluster" : collection;
      const expected = approvedPrivileges[privilegeKey];
      if (
        expected === undefined
        || !sameStructure(
          privilege.resource,
          definition.source === "inspector"
            ? expected.resource
            : { db: sourceIdentity.databases?.[0], collection },
        )
        || !sameStructure([...privilege.actions ?? []].sort(), [...expected.actions].sort())
      ) {
        fail(`La matriz no coincide con los privilegios aprobados para ${definition.kind}.`);
      }
    }
    const privileges = sourceIdentity.privileges.map((privilege) => {
      const collection = privilege?.resource?.collection;
      const actions = privilege?.actions;
      if (
        (definition.source === "inspector"
          ? !sameStructure(privilege?.resource, { cluster: true })
          : typeof collection !== "string"
            || !["", "processed_pdfs", "fs.files", "fs.chunks"].includes(collection))
        || !Array.isArray(actions)
        || actions.length === 0
        || any(actions, (action) => ![
          "find", "insert", "update", "remove", "createIndex", "listIndexes",
          "listCollections", "createCollection", "dropCollection", "inprog",
        ].includes(action))
        || new Set(actions).size !== actions.length
        || (definition.source === "inspector"
          && (actions.length !== 1 || actions[0] !== "inprog"))
        || (definition.source !== "inspector" && collection === ""
          && any(actions, (action) => action !== "listCollections"))
      ) {
        fail(`La matriz contiene un privilegio no permitido para ${definition.kind}.`);
      }
      return {
        resource: definition.source === "inspector"
          ? { cluster: true }
          : { db: definition.database, collection },
        actions: [...actions],
      };
    });
    accounts.push({
      kind: definition.kind,
      username,
      database: definition.database,
      roleName,
      privileges,
      allowLegacyReadWrite: ["application", "testing"].includes(definition.kind),
    });
  }

  if (
    new Set(accounts.map((account) => account.username)).size !== accounts.length
    || new Set(accounts.map((account) => `${account.database}:${account.roleName}`)).size !== accounts.length
  ) {
    fail("Las identidades y roles deben ser únicos en sus namespaces.");
  }
  return accounts;
}

function readUser(databaseName, username) {
  try {
    return db.getSiblingDB(databaseName).getUser(username, { showPrivileges: true });
  } catch (_error) {
    fail("No se pudieron inspeccionar las identidades existentes; no se realizó ningún cambio.");
  }
}

function readRole(databaseName, roleName) {
  try {
    return db.getSiblingDB(databaseName).getRole(roleName, {
      showPrivileges: true,
      showBuiltinRoles: true,
    });
  } catch (_error) {
    fail("No se pudieron inspeccionar los roles existentes; no se realizó ningún cambio.");
  }
}

function allUsersAcrossDatabases() {
  try {
    // A target database may not exist yet, in which case usersInfo: 1 is an
    // IllegalOperation. Bootstrap root can enumerate all principals safely.
    const result = db.getSiblingDB("admin").runCommand({
      usersInfo: { forAllDBs: true },
      showPrivileges: false,
    });
    if (result?.ok !== 1) fail("MongoDB rechazó la consulta de usuarios.");
    return result?.users ?? [];
  } catch (error) {
    fail(`No se pudieron inspeccionar los usuarios del namespace (${error?.codeName ?? error?.code ?? "MongoError"}); no se realizó ningún cambio.`);
  }
}

function allUsers(databaseName, inventory) {
  return inventory.filter((user) => user.db === databaseName);
}

function expectedDirectRole(account) {
  return [{ role: account.roleName, db: account.database }];
}

function roleMatches(role, account) {
  return role !== null
    && role !== undefined
    && role.role === account.roleName
    && role.db === account.database
    && role.isBuiltin === false
    && Array.isArray(role.roles)
    && role.roles.length === 0
    && Array.isArray(role.inheritedRoles)
    && role.inheritedRoles.length === 0
    && (!role.authenticationRestrictions || role.authenticationRestrictions.length === 0)
    && sameStructure(role.privileges, account.privileges)
    && sameStructure(role.inheritedPrivileges, account.privileges);
}

function userRoleStateMatches(user, account) {
  if (user === null || user === undefined) return false;
  const expected = expectedDirectRole(account);
  return sameStructure(user.roles, expected)
    && sameStructure(user.inheritedRoles, expected)
    && sameStructure(user.inheritedPrivileges, account.privileges);
}

function isLegacyReadWriteUser(user, account) {
  return account.allowLegacyReadWrite
    && user !== null
    && user !== undefined
    && sameStructure(user.roles, [{ role: "readWrite", db: account.database }]);
}

function prevalidate(matrix, config, accounts) {
  const userInventory = allUsersAcrossDatabases();
  if (!Array.isArray(userInventory)) fail("MongoDB devolvió un inventario de usuarios inválido.");
  const observed = accounts.map((account) => ({
    ...account,
    usersByDatabase: {
      [account.database]: readUser(account.database, account.username),
    },
    role: readRole(account.database, account.roleName),
  }));

  const allInventoryUsers = userInventory.map((user) => ({
    ...user,
    expanded: readUser(user.db, user.user),
  }));
  for (const account of observed) {
    const collidingUser = userInventory.find((user) =>
      user.user === account.username && user.db !== account.database);
    if (collidingUser) {
      fail(`La identidad ${account.username} existe en un authSource incompatible; no se modificó.`);
    }
    const currentUser = account.usersByDatabase[account.database];
    if (
      currentUser != null
      && !userRoleStateMatches(currentUser, account)
      && !isLegacyReadWriteUser(currentUser, account)
      && !(Array.isArray(currentUser.roles) && currentUser.roles.length === 0)
    ) {
      fail(`La identidad ${account.username} tiene roles directos ajenos; no se modificó.`);
    }
    if (currentUser?.authenticationRestrictions?.length) {
      fail(`La identidad ${account.username} tiene restricciones no administradas; no se modificó.`);
    }

    for (const user of allInventoryUsers) {
      if (user.user === account.username && user.db === account.database) continue;
      const consumesManagedRole = any(user.expanded?.inheritedRoles,
        (role) => role.role === account.roleName && role.db === account.database,
      );
      if (consumesManagedRole) {
        fail(`El rol reservado ${account.roleName} está asignado a una identidad ajena; no se modificó.`);
      }
    }
    if (
      account.role != null
      && (account.role.isBuiltin === true
        || !Array.isArray(account.role.roles)
        || account.role.roles.length > 0
        || account.role.authenticationRestrictions?.length)
    ) {
      fail(`El rol reservado ${account.roleName} tiene herencia o restricciones ajenas; no se modificó.`);
    }
  }

  const passwords = readJsonEnvironment("PROVISION_MONGO_PASSWORDS_JSON", false);
  if (passwords === null || typeof passwords !== "object" || Array.isArray(passwords)) {
    fail("La lista de secretos de provisionamiento debe ser un objeto JSON.");
  }
  const missingUsers = observed.filter(
    (account) => account.usersByDatabase[account.database] == null,
  );
  const rotation = config.rotation;
  let rotationAccount = null;
  if (rotation !== undefined && rotation !== null) {
    if (
      typeof rotation !== "object"
      || !isIdentifier(rotation.username)
      || rotation.confirmation !== `ROTATE_PASSWORD:${rotation.username}`
    ) {
      fail("La rotación requiere username y confirmación explícita ROTATE_PASSWORD:<username>.");
    }
    rotationAccount = observed.find((account) => account.username === rotation.username);
    if (!rotationAccount || rotationAccount.usersByDatabase[rotationAccount.database] == null) {
      fail("La identidad a rotar debe existir en su authSource configurado.");
    }
    if (isLegacyReadWriteUser(
      rotationAccount.usersByDatabase[rotationAccount.database],
      rotationAccount,
    )) {
      // A legacy role migration and password rotation may be combined; the
      // user is still the configured identity, and neither operation deletes it.
    }
  }

  // Secret stores commonly expose the complete account set on every run. A
  // value for an existing account is ignored unless rotation is explicit.
  const acceptedPasswordKeys = new Set(observed.map(({ username }) => username));
  if (rotationAccount) {
    acceptedPasswordKeys.add(rotationAccount.username);
    acceptedPasswordKeys.add(`${rotationAccount.username}Confirm`);
  }
  for (const key of Object.keys(passwords)) {
    if (!acceptedPasswordKeys.has(key)) {
      fail("Se proporcionó un secreto para una identidad existente sin rotación explícita.");
    }
  }
  if (rotationAccount && !Object.hasOwn(passwords, `${rotationAccount.username}Confirm`)) {
    // Interactive mode obtains the confirmation with a second hidden prompt.
  }
  return { observed, passwords, missingUsers, rotationAccount };
}

function collectPassword(username, supplied, purpose) {
  const first = supplied ?? passwordPrompt(
    `${purpose} para ${username} (entrada oculta): `,
  );
  if (typeof first !== "string" || first.length < 16) {
    fail(`La contraseña de ${username} debe contener al menos 16 caracteres.`);
  }
  promptedSecrets.add(first);
  return first;
}

function collectSecrets(plan, config) {
  const newPasswords = {};
  for (const account of plan.missingUsers) {
    newPasswords[account.username] = collectPassword(
      account.username,
      Object.hasOwn(plan.passwords, account.username)
        ? plan.passwords[account.username]
        : undefined,
      "Contraseña nueva",
    );
  }

  let rotation = null;
  if (plan.rotationAccount) {
    const username = plan.rotationAccount.username;
    const first = collectPassword(
      username,
      Object.hasOwn(plan.passwords, username) ? plan.passwords[username] : undefined,
      "Nueva contraseña de rotación",
    );
    const confirmation = Object.hasOwn(plan.passwords, `${username}Confirm`)
      ? plan.passwords[`${username}Confirm`]
      : passwordPrompt(`Confirme la nueva contraseña de ${username} (entrada oculta): `);
    if (confirmation !== first) fail("La confirmación de rotación no coincide.");
    rotation = { account: plan.rotationAccount, password: first };
  }

  const distinctPasswords = [...Object.values(newPasswords), ...(rotation ? [rotation.password] : [])];
  if (new Set(distinctPasswords).size !== distinctPasswords.length) {
    fail("Las identidades deben usar contraseñas nuevas distintas.");
  }
  return { newPasswords, rotation };
}

function applyRolePlan(accounts) {
  for (const account of accounts) {
    const current = readRole(account.database, account.roleName);
    if (roleMatches(current, account)) continue;
    try {
      if (current == null) {
        db.getSiblingDB(account.database).createRole({
          role: account.roleName,
          privileges: account.privileges,
          roles: [],
        });
        print(`Rol creado: ${account.roleName} en ${account.database}.`);
      } else {
        db.getSiblingDB(account.database).updateRole(account.roleName, {
          privileges: account.privileges,
          roles: [],
        });
        print(`Rol administrado reconciliado: ${account.roleName} en ${account.database}.`);
      }
    } catch (_error) {
      fail(`No se pudo aplicar el rol administrado ${account.roleName}; vuelva a ejecutar para recuperar.`);
    }
  }
}

function applyUserPlan(accounts, newPasswords) {
  for (const account of accounts) {
    const current = readUser(account.database, account.username);
    if (current == null) {
      try {
        db.getSiblingDB(account.database).createUser({
          user: account.username,
          pwd: newPasswords[account.username],
          roles: expectedDirectRole(account),
        });
        print(`Identidad creada: ${account.username} en ${account.database}.`);
      } catch (_error) {
        fail(`No se pudo crear ${account.username}; los cambios anteriores se conservaron.`);
      }
      continue;
    }
    if (userRoleStateMatches(current, account)) continue;
    try {
      // Omitting pwd is intentional: this changes only the role assignment and
      // preserves the existing credential during readWrite -> custom migration.
      db.getSiblingDB(account.database).updateUser(account.username, {
        roles: expectedDirectRole(account),
      });
      print(`Roles reconciliados sin cambiar contraseña: ${account.username}.`);
    } catch (_error) {
      fail(`No se pudieron reconciliar los roles de ${account.username}; vuelva a ejecutar para recuperar.`);
    }
  }
}

function applyRotation(rotation) {
  if (!rotation) return;
  try {
    db.getSiblingDB(rotation.account.database).updateUser(rotation.account.username, {
      pwd: rotation.password,
    });
    print(`Rotación explícita completada para ${rotation.account.username}.`);
  } catch (_error) {
    fail(`No se pudo completar la rotación explícita de ${rotation.account.username}.`);
  }
}

function verifyFinalState(accounts) {
  for (const account of accounts) {
    const role = readRole(account.database, account.roleName);
    const user = readUser(account.database, account.username);
    if (!roleMatches(role, account) || !userRoleStateMatches(user, account)) {
      fail(`La verificación efectiva falló para ${account.username}; no se modificaron datos.`);
    }
    if (
      any(user.inheritedRoles, (entry) => entry.role === "root" || entry.role === "readWrite")
      || any(user.inheritedPrivileges, ({ resource }) =>
        resource.anyResource === true
        || (account.kind === "inspector"
          ? resource.cluster !== true
          : resource.cluster === true || resource.db !== account.database))
    ) {
      fail(`La identidad ${account.username} conserva privilegios fuera de la matriz.`);
    }
  }
}

try {
  const matrix = readJsonEnvironment("PROVISION_MONGO_ROLE_MATRIX_JSON");
  const config = readJsonEnvironment("PROVISION_MONGO_CONFIG_JSON");
  const accounts = buildAccounts(matrix, config);
  verifyBootstrapSession();
  const plan = prevalidate(matrix, config, accounts);
  const { newPasswords, rotation } = collectSecrets(plan, config);

  // All configuration, collision, role, user, and password checks complete
  // before the first role/user mutation. Re-running safely resumes partial work.
  applyRolePlan(accounts);
  applyUserPlan(plan.observed, newPasswords);
  applyRotation(rotation);
  verifyFinalState(plan.observed);
  print("Provisionamiento completo; contraseñas existentes preservadas salvo rotación explícita.");
} catch (error) {
  const message = error instanceof ProvisionError
    ? error.message
    : `Error inesperado (${error?.name ?? "Error"}): ${safeErrorMessage(error)}`;
  print(`Provisionamiento abortado: ${message}`);
  quit(1);
}
