const required = [
  "PROVISION_MONGO_ROLE_MATRIX_JSON",
  "PROVISION_MONGO_CONFIG_JSON",
  "PROVISION_MONGO_PASSWORDS_JSON",
];
const configured = required.map((name) => Boolean(process.env[name]));
if (configured.some(Boolean)) {
  if (!configured.every(Boolean)) {
    throw new Error("B5 fixture provisioning configuration is incomplete.");
  }
  const bootstrap = db.getSiblingDB("admin");
  const authenticated = bootstrap.auth(
    process.env.MONGO_INITDB_ROOT_USERNAME,
    process.env.MONGO_INITDB_ROOT_PASSWORD,
  );
  if (!authenticated) {
    throw new Error("B5 fixture bootstrap authentication failed.");
  }
  if (!load("/fixture/provision_mongo_users.js")) {
    throw new Error("B5 fixture role provisioning failed.");
  }
}
