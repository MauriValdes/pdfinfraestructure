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
