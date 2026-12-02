const admin = db.getSiblingDB("admin");
const appPassword = process.env.STAGE6_APP_PASSWORD;
const backupPassword = process.env.STAGE6_BACKUP_PASSWORD;
const restorePassword = process.env.STAGE6_RESTORE_PASSWORD;
const testPassword = process.env.STAGE6_TEST_PASSWORD;
const inspectorPassword = process.env.STAGE6_INSPECTOR_PASSWORD;
const seedMode = process.env.STAGE6_FIXTURE_SEED_MODE || "matrix";

function appPrivileges(databaseName) {
  return [
    {
      resource: { db: databaseName, collection: "processed_pdfs" },
      actions: ["find", "insert", "update", "remove", "createIndex"],
    },
    {
      resource: { db: databaseName, collection: "fs.files" },
      actions: ["find", "insert", "remove", "createIndex"],
    },
    {
      resource: { db: databaseName, collection: "fs.chunks" },
      actions: ["find", "insert", "remove", "createIndex"],
    },
  ];
}

if (seedMode === "matrix") {
admin.createRole({
  role: "stage6Application",
  privileges: appPrivileges("pdf_database_dev"),
  roles: [],
});
admin.createUser({
  user: "pdf_ms3_app",
  pwd: appPassword,
  roles: [{ role: "stage6Application", db: "admin" }],
});

admin.createRole({
  role: "stage6Backup",
  privileges: [
    {
      resource: { db: "pdf_database_dev", collection: "" },
      actions: ["listCollections"],
    },
    ...["processed_pdfs", "fs.files", "fs.chunks"].map((collection) => ({
      resource: { db: "pdf_database_dev", collection },
      actions: ["find", "listIndexes"],
    })),
  ],
  roles: [],
});
admin.createUser({
  user: "pdf_mongo_backup",
  pwd: backupPassword,
  roles: [{ role: "stage6Backup", db: "admin" }],
});

admin.createRole({
  role: "stage6Restore",
  privileges: [
    {
      resource: { db: "stage6_restore", collection: "" },
      actions: ["listCollections"],
    },
    ...["processed_pdfs", "fs.files", "fs.chunks"].map((collection) => ({
      resource: { db: "stage6_restore", collection },
      actions: ["insert", "createIndex", "createCollection", "dropCollection"],
    })),
  ],
  roles: [],
});
admin.createUser({
  user: "pdf_mongo_restore",
  pwd: restorePassword,
  roles: [{ role: "stage6Restore", db: "admin" }],
});

admin.createRole({
  role: "stage6Testing",
  privileges: appPrivileges("pdf_database_test"),
  roles: [],
});
admin.createUser({
  user: "pdf_ms3_test",
  pwd: testPassword,
  roles: [{ role: "stage6Testing", db: "admin" }],
});
db.getSiblingDB("pdf_database_test").createRole({
  role: "stage6IndexInspection",
  privileges: [{
    resource: { db: "pdf_database_test", collection: "processed_pdfs" },
    actions: ["listIndexes"],
  }],
  roles: [],
});
db.getSiblingDB("pdf_database_test").createUser({
  user: "pdf_ms3_test_inspector",
  pwd: inspectorPassword,
  roles: [{ role: "stage6IndexInspection", db: "pdf_database_test" }],
});
} else if (seedMode === "bootstrap-only") {
  print("Stage 6 disposable fixture: bootstrap account only.");
} else {
  throw new Error("Unknown Stage 6 fixture seed mode.");
}
