const lab = db.getSiblingDB("isolation_lab");
if (process.env.LAB_WRITER_PASSWORD && process.env.LAB_OFFLINE_PASSWORD) {
  lab.createUser({
    user: "writer",
    pwd: process.env.LAB_WRITER_PASSWORD,
    roles: [{ role: "readWrite", db: "isolation_lab" }],
  });
  lab.createUser({
    user: "offline",
    pwd: process.env.LAB_OFFLINE_PASSWORD,
    roles: [
      { role: "readWrite", db: "isolation_lab" },
      { role: "clusterMonitor", db: "admin" },
    ],
  });
}
if (process.env.LAB_BACKUP_PASSWORD) {
  lab.createRole({
    role: "pdfinfra_backup_v1",
    privileges: [
      {
        resource: { db: "isolation_lab", collection: "" },
        actions: ["listCollections"],
      },
      ...["processed_pdfs", "fs.files", "fs.chunks"].map((collection) => ({
        resource: { db: "isolation_lab", collection },
        actions: ["find", "listIndexes"],
      })),
    ],
    roles: [],
  });
  lab.createUser({
    user: "pdf_mongo_backup",
    pwd: process.env.LAB_BACKUP_PASSWORD,
    roles: [{ role: "pdfinfra_backup_v1", db: "isolation_lab" }],
  });
}
