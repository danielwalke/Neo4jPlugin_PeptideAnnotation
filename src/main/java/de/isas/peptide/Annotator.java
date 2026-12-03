package de.isas.peptide;

import java.util.ArrayList;
import java.util.HashMap;
import java.util.HashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.TreeMap;
import org.neo4j.graphdb.Direction;
import org.neo4j.graphdb.Label;
import org.neo4j.graphdb.Node;
import org.neo4j.graphdb.Relationship;
import org.neo4j.graphdb.RelationshipType;

/**
 * "LCA" re-annotation: an annotation is kept for a peptide if at least `threshold` of all matched
 * proteins carry it (1.0 = shared by every hit, 0.8, 0.5). Denominator = all matched proteins of the
 * mode (proteins without annotation count against the annotation, so ambiguity is never hidden).
 * Modes: "swissprot" (reviewed proteins only) and "swissprot+trembl" (all; TrEMBL is not manually verified).
 */
final class Annotator {
    static final List<String> ALL_TYPES = List.of("GO", "InterPro", "EC", "CAZy", "KEGG_KO", "eggNOG");

    private static final RelationshipType ANNOTATED_WITH = RelationshipType.withName("ANNOTATED_WITH");
    private static final RelationshipType HAS_INTERPRO = RelationshipType.withName("HAS_INTERPRO");
    private static final RelationshipType HAS_EC = RelationshipType.withName("HAS_EC");
    private static final RelationshipType MEMBER_OF = RelationshipType.withName("MEMBER_OF");
    private static final RelationshipType IS_A = RelationshipType.withName("IS_A");
    private static final Label CAZY = Label.label("CazyFamily");
    private static final Label KO = Label.label("KeggOrthology");
    private static final Label EGGNOG = Label.label("EggNOGGroup");
    private static final Label GO = Label.label("GOTerm");

    static final class Row {
        String mode; double threshold; long nProteins; long nNotInGraph;
        String type, id, name; Long nSupport; Double support;
    }

    private final Set<String> types;
    private final boolean propagateGo;
    private final Map<String, Set<Node>> goAncestors = new HashMap<>();

    Annotator(Set<String> types, boolean propagateGo) {
        this.types = types;
        this.propagateGo = propagateGo;
    }

    private Set<Node> ancestors(Node go) {
        Set<Node> cached = goAncestors.get(go.getElementId());
        if (cached != null) return cached;
        Set<Node> seen = new HashSet<>();
        java.util.ArrayDeque<Node> q = new java.util.ArrayDeque<>();
        q.add(go);
        while (!q.isEmpty()) {
            Node n = q.poll();
            for (Relationship r : n.getRelationships(Direction.OUTGOING, IS_A)) {
                Node p = r.getEndNode();
                if (p.hasLabel(GO) && seen.add(p)) q.add(p);
            }
        }
        goAncestors.put(go.getElementId(), seen);
        return seen;
    }

    /** key "TYPE\tid" -> annotation node, for one protein. */
    private Map<String, Node> annotationsOf(Node prot) {
        Map<String, Node> out = new HashMap<>();
        if (types.contains("GO"))
            for (Relationship r : prot.getRelationships(Direction.OUTGOING, ANNOTATED_WITH)) {
                Node g = r.getEndNode();
                out.put("GO\t" + g.getProperty("id"), g);
                if (propagateGo)
                    for (Node a : ancestors(g)) out.put("GO\t" + a.getProperty("id"), a);
            }
        if (types.contains("InterPro"))
            for (Relationship r : prot.getRelationships(Direction.OUTGOING, HAS_INTERPRO))
                out.put("InterPro\t" + r.getEndNode().getProperty("id"), r.getEndNode());
        if (types.contains("EC"))
            for (Relationship r : prot.getRelationships(Direction.OUTGOING, HAS_EC))
                out.put("EC\t" + r.getEndNode().getProperty("id"), r.getEndNode());
        for (Relationship r : prot.getRelationships(Direction.OUTGOING, MEMBER_OF)) {
            Node o = r.getEndNode();
            String t = o.hasLabel(CAZY) ? "CAZy" : o.hasLabel(KO) ? "KEGG_KO" : o.hasLabel(EGGNOG) ? "eggNOG" : null;
            if (t != null && types.contains(t)) out.put(t + "\t" + o.getProperty("id"), o);
        }
        return out;
    }

    List<Row> annotate(List<Peptides.Hit> hits, List<Double> thresholds) {
        Map<String, Node> nodes = new HashMap<>();
        Map<String, int[]> cntAll = new HashMap<>(), cntSp = new HashMap<>();
        int all = 0, sp = 0, missing = 0, missingSp = 0;
        for (Peptides.Hit h : hits) {
            all++;
            boolean rev = h.node() != null && Peptides.reviewed(h.node());
            if (rev) sp++;
            if (h.node() == null) { missing++; continue; }
            for (var e : annotationsOf(h.node()).entrySet()) {
                nodes.putIfAbsent(e.getKey(), e.getValue());
                cntAll.computeIfAbsent(e.getKey(), k -> new int[1])[0]++;
                if (rev) cntSp.computeIfAbsent(e.getKey(), k -> new int[1])[0]++;
            }
        }
        List<Row> rows = new ArrayList<>();
        emit(rows, "swissprot", sp, 0, cntSp, nodes, thresholds);
        emit(rows, "swissprot+trembl", all, missing, cntAll, nodes, thresholds);
        return rows;
    }

    private void emit(List<Row> rows, String mode, int denom, int missing, Map<String, int[]> cnt,
                      Map<String, Node> nodes, List<Double> thresholds) {
        Map<String, int[]> sorted = new TreeMap<>(cnt);
        for (double thr : thresholds) {
            boolean any = false;
            if (denom > 0) {
                for (var e : sorted.entrySet()) {
                    int n = e.getValue()[0];
                    if (n + 1e-9 < thr * denom) continue;
                    String[] k = e.getKey().split("\t", 2);
                    Row r = new Row();
                    r.mode = mode; r.threshold = thr; r.nProteins = denom; r.nNotInGraph = missing;
                    r.type = k[0]; r.id = k[1];
                    Object nm = nodes.get(e.getKey()).getProperty("name", null);
                    r.name = nm == null ? null : nm.toString();
                    r.nSupport = (long) n; r.support = (double) n / denom;
                    rows.add(r);
                    any = true;
                }
            }
            if (!any) {
                Row r = new Row();
                r.mode = mode; r.threshold = thr; r.nProteins = denom; r.nNotInGraph = missing;
                rows.add(r); // explicit "nothing passes" row (annotation columns null)
            }
        }
    }
}
