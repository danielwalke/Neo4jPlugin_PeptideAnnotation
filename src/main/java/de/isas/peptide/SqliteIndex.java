package de.isas.peptide;

import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.sql.Connection;
import java.sql.DriverManager;
import java.sql.PreparedStatement;
import java.sql.ResultSet;
import java.sql.SQLException;
import java.util.ArrayList;
import java.util.List;
import java.util.Properties;
import java.util.concurrent.ConcurrentHashMap;
import java.util.zip.CRC32;

/**
 * Read-only access to the sharded SQLite peptide index.
 * Shard = crc32(sequence_il) % 256, file pep_NNN.sqlite, table pep(seq TEXT, acc TEXT, PRIMARY KEY(seq,acc)) WITHOUT ROWID.
 */
final class SqliteIndex {
    static final int SHARDS = 256;
    private static final ConcurrentHashMap<Integer, Connection> CONNS = new ConcurrentHashMap<>();

    private SqliteIndex() {}

    static Path dir() {
        String d = System.getenv("PEPTIDE_DB_DIR");
        if (d == null || d.isBlank()) d = System.getenv().getOrDefault("NEO4J_HOME", "/var/lib/neo4j") + "/peptide_db";
        return Path.of(d);
    }

    static int shard(String il) {
        CRC32 c = new CRC32();
        c.update(il.getBytes(StandardCharsets.UTF_8));
        return (int) (c.getValue() % SHARDS);
    }

    private static Connection conn(int shard) throws SQLException {
        Connection c = CONNS.get(shard);
        if (c != null) return c;
        Path f = dir().resolve(String.format("pep_%03d.sqlite", shard));
        if (!Files.isRegularFile(f)) {
            throw new IllegalStateException("Peptide index shard missing: " + f + " (set PEPTIDE_DB_DIR, see README)");
        }
        Properties p = new Properties();
        p.setProperty("open_mode", "1"); // SQLITE_OPEN_READONLY
        Connection n = DriverManager.getConnection("jdbc:sqlite:" + f, p);
        Connection prev = CONNS.putIfAbsent(shard, n);
        if (prev != null) { try { n.close(); } catch (SQLException ignored) { } return prev; }
        return n;
    }

    /** Accessions (without the "UniProtKB:" prefix) for an I/L-normalised peptide sequence. */
    static List<String> lookup(String il, long max) {
        try {
            Connection c = conn(shard(il));
            List<String> out = new ArrayList<>();
            synchronized (c) {
                try (PreparedStatement ps = c.prepareStatement("SELECT acc FROM pep WHERE seq = ?")) {
                    ps.setString(1, il);
                    try (ResultSet rs = ps.executeQuery()) {
                        while (rs.next()) {
                            out.add(rs.getString(1));
                            if (max > 0 && out.size() >= max) break;
                        }
                    }
                }
            }
            return out;
        } catch (SQLException e) {
            throw new IllegalStateException("Peptide index query failed: " + e.getMessage(), e);
        }
    }
}
