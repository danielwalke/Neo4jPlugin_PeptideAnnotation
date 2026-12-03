package de.isas.peptide;

import java.io.BufferedReader;
import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.Iterator;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.NoSuchElementException;

/** Minimal streaming CSV/TSV reader restricted to the Neo4j import directory. */
final class Csv implements Iterator<Map<String, Object>>, AutoCloseable {
    private static final String[] PEPTIDE_COLUMNS = {
        "peptide", "sequence", "stripped_sequence", "peptide_sequence", "stripped_peptide", "seq"
    };

    private final BufferedReader reader;
    private final char delim;
    final List<String> header;
    final String peptideColumn;
    private Map<String, Object> next;

    static Path importDir() {
        String d = System.getenv("PEPTIDE_IMPORT_DIR");
        if (d == null || d.isBlank()) {
            String home = System.getenv().getOrDefault("NEO4J_HOME", "/var/lib/neo4j");
            d = home + "/import";
        }
        return Path.of(d).toAbsolutePath().normalize();
    }

    static Csv open(String file, String column) {
        try {
            Path root = importDir().toRealPath();
            Path p = Path.of(file);
            p = (p.isAbsolute() ? p : root.resolve(p)).toRealPath();
            if (!p.startsWith(root)) {
                throw new IllegalArgumentException("File must be inside the import directory " + root);
            }
            return new Csv(Files.newBufferedReader(p, StandardCharsets.UTF_8), column);
        } catch (IOException e) {
            throw new IllegalArgumentException("Cannot read '" + file + "' in " + importDir() + ": " + e.getMessage());
        }
    }

    private Csv(BufferedReader r, String column) throws IOException {
        this.reader = r;
        String line = r.readLine();
        if (line == null) throw new IllegalArgumentException("Empty file");
        if (line.startsWith("﻿")) line = line.substring(1);
        this.delim = line.indexOf('\t') >= 0 ? '\t' : (line.indexOf(';') >= 0 && line.indexOf(',') < 0 ? ';' : ',');
        this.header = split(line);
        String pc = null;
        if (column != null) {
            for (String h : header) if (h.equalsIgnoreCase(column)) pc = h;
            if (pc == null) throw new IllegalArgumentException("Column '" + column + "' not in header " + header);
        } else {
            outer:
            for (String cand : PEPTIDE_COLUMNS)
                for (String h : header)
                    if (h.trim().equalsIgnoreCase(cand)) { pc = h; break outer; }
            if (pc == null) pc = header.get(0);
        }
        this.peptideColumn = pc;
        advance();
    }

    private List<String> split(String line) {
        List<String> out = new ArrayList<>();
        StringBuilder sb = new StringBuilder();
        boolean q = false;
        for (int i = 0; i < line.length(); i++) {
            char c = line.charAt(i);
            if (q) {
                if (c == '"') {
                    if (i + 1 < line.length() && line.charAt(i + 1) == '"') { sb.append('"'); i++; }
                    else q = false;
                } else sb.append(c);
            } else if (c == '"') q = true;
            else if (c == delim) { out.add(sb.toString().trim()); sb.setLength(0); }
            else sb.append(c);
        }
        out.add(sb.toString().trim());
        return out;
    }

    private void advance() {
        try {
            String line;
            while ((line = reader.readLine()) != null) {
                if (line.isBlank()) continue;
                List<String> f = split(line);
                Map<String, Object> row = new LinkedHashMap<>();
                for (int i = 0; i < header.size(); i++) row.put(header.get(i), i < f.size() ? f.get(i) : null);
                next = row;
                return;
            }
            next = null;
        } catch (IOException e) {
            throw new IllegalStateException(e);
        }
    }

    @Override public boolean hasNext() { return next != null; }

    @Override public Map<String, Object> next() {
        if (next == null) throw new NoSuchElementException();
        Map<String, Object> r = next;
        advance();
        return r;
    }

    @Override public void close() {
        try { reader.close(); } catch (IOException ignored) { }
    }
}
