const lab = db.getSiblingDB("isolation_lab");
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
