package de.isas.peptide;

import java.util.ArrayList;
import java.util.List;
import org.neo4j.graphdb.Label;
import org.neo4j.graphdb.Node;
import org.neo4j.graphdb.Transaction;

/** Sequence normalisation and peptide -> protein matching (index in SQLite, annotations in Neo4j). */
final class Peptides {
    static final Label PROTEIN = Label.label("Protein");

    private Peptides() {}

    /** Upper-case, drop modification annotations like (ox) / [UNIMOD:4] and any non-letter. */
    static String clean(String raw) {
        if (raw == null) return "";
        String s = raw.replaceAll("\\([^)]*\\)|\\[[^\\]]*\\]", "");
        StringBuilder sb = new StringBuilder(s.length());
        for (int i = 0; i < s.length(); i++) {
            char c = Character.toUpperCase(s.charAt(i));
            if (c >= 'A' && c <= 'Z') sb.append(c);
        }
        return sb.toString();
    }

    /** Mass spectrometry cannot separate isoleucine and leucine: map I -> L. */
    static String il(String seq) {
        return seq.replace('I', 'L');
    }

    /** A protein hit from the peptide index; node is null if the accession is not in the graph. */
    record Hit(String accession, Node node) {}

    /**
     * Looks the I/L-normalised peptide up in the SQLite shard (B-tree on (seq, acc)) and resolves the
     * accessions to Protein nodes through the protein_id index.
     */
    static List<Hit> proteinsFor(Transaction tx, String il, long max) {
        List<Hit> out = new ArrayList<>();
        if (il.isEmpty()) return out;
        for (String acc : SqliteIndex.lookup(il, max)) {
            Node n = tx.findNode(PROTEIN, "id", "UniProtKB:" + acc);
            out.add(new Hit(acc, n));
        }
        return out;
    }

    static boolean reviewed(Node p) {
        Object v = p.getProperty("reviewed", Boolean.FALSE);
        return v instanceof Boolean b && b;
    }
}
