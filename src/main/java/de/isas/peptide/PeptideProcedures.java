package de.isas.peptide;

import java.util.ArrayList;
import java.util.HashSet;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.stream.Stream;
import java.util.stream.StreamSupport;
import org.neo4j.graphdb.Node;
import org.neo4j.graphdb.Transaction;
import org.neo4j.procedure.Description;
import org.neo4j.procedure.Context;
import org.neo4j.procedure.Mode;
import org.neo4j.procedure.Name;
import org.neo4j.procedure.Procedure;
import org.neo4j.procedure.UserFunction;

public class PeptideProcedures {
    @Context public Transaction tx;

    // ---------- result records ----------
    public static class LookupRow {
        public Map<String, Object> row;      // CSV row (null for single / list calls)
        public String peptide;               // as given
        public String peptide_il;            // cleaned, I->L normalised
        public String protein_id;            // UniProtKB:ACC (null when no hit)
        public String accession;
        public Boolean reviewed;             // Swiss-Prot (true) / TrEMBL (false); null if not in graph
        public Boolean in_graph;
        public String name;
        public Long n_proteins;
    }

    public static class AnnotationRow {
        public Map<String, Object> row;
        public String peptide;
        public String peptide_il;
        public String mode;                  // swissprot | swissprot+trembl
        public Double threshold;             // 1.0 / 0.8 / 0.5
        public Long n_proteins;              // matched proteins in this mode
        public Long n_not_in_graph;
        public String annotation_type;       // GO | InterPro | EC | CAZy | KEGG_KO | eggNOG
        public String annotation_id;
        public String annotation_name;
        public Long n_support;
        public Double support;
    }

    // ---------- helpers ----------
    private static long maxProteins(Map<String, Object> c) {
        Object v = c == null ? null : c.get("maxProteins");
        return v instanceof Number n ? n.longValue() : 0L;
    }

    private static List<Double> thresholds(Map<String, Object> c) {
        Object v = c == null ? null : c.get("thresholds");
        List<Double> out = new ArrayList<>();
        if (v instanceof List<?> l) for (Object o : l) out.add(((Number) o).doubleValue());
        if (out.isEmpty()) out.addAll(List.of(1.0, 0.8, 0.5));
        return out;
    }

    private Annotator annotator(Map<String, Object> c) {
        Object t = c == null ? null : c.get("types");
        HashSet<String> types = new HashSet<>();
        if (t instanceof List<?> l) for (Object o : l) types.add(o.toString());
        else types.addAll(Annotator.ALL_TYPES);
        Object p = c == null ? null : c.get("propagateGo");
        return new Annotator(types, p instanceof Boolean b && b);
    }

    private Stream<LookupRow> lookupOne(Map<String, Object> csvRow, String raw, long max) {
        String il = Peptides.il(Peptides.clean(raw));
        List<Peptides.Hit> hits = Peptides.proteinsFor(tx, il, max);
        List<LookupRow> out = new ArrayList<>();
        if (hits.isEmpty()) {
            LookupRow r = new LookupRow();
            r.row = csvRow; r.peptide = raw; r.peptide_il = il; r.n_proteins = 0L;
            out.add(r);
        }
        for (Peptides.Hit h : hits) {
            LookupRow r = new LookupRow();
            r.row = csvRow; r.peptide = raw; r.peptide_il = il;
            r.protein_id = "UniProtKB:" + h.accession(); r.accession = h.accession();
            r.in_graph = h.node() != null;
            if (h.node() != null) {
                r.reviewed = Peptides.reviewed(h.node());
                Object nm = h.node().getProperty("name", null);
                r.name = nm == null ? null : nm.toString();
            }
            r.n_proteins = (long) hits.size();
            out.add(r);
        }
        return out.stream();
    }

    private Stream<AnnotationRow> annotateOne(Map<String, Object> csvRow, String raw, Map<String, Object> cfg,
                                              Annotator an) {
        String il = Peptides.il(Peptides.clean(raw));
        List<Peptides.Hit> hits = Peptides.proteinsFor(tx, il, maxProteins(cfg));
        List<AnnotationRow> out = new ArrayList<>();
        for (Annotator.Row a : an.annotate(hits, thresholds(cfg))) {
            AnnotationRow r = new AnnotationRow();
            r.row = csvRow; r.peptide = raw; r.peptide_il = il;
            r.mode = a.mode; r.threshold = a.threshold; r.n_proteins = a.nProteins; r.n_not_in_graph = a.nNotInGraph;
            r.annotation_type = a.type; r.annotation_id = a.id; r.annotation_name = a.name;
            r.n_support = a.nSupport; r.support = a.support;
            out.add(r);
        }
        return out.stream();
    }

    private static <T> Stream<T> csvStream(String file, Map<String, Object> cfg,
                                           java.util.function.BiFunction<Map<String, Object>, String, Stream<T>> f) {
        Object col = cfg == null ? null : cfg.get("column");
        Csv csv = Csv.open(file, col == null ? null : col.toString());
        Iterable<Map<String, Object>> it = () -> csv;
        return StreamSupport.stream(it.spliterator(), false)
                .flatMap(row -> {
                    Object v = row.get(csv.peptideColumn);
                    return f.apply(row, v == null ? "" : v.toString());
                })
                .onClose(csv::close);
    }

    // ---------- procedures ----------
    @Procedure(name = "peptide.lookup", mode = Mode.READ)
    @Description("peptide.lookup(peptide, {maxProteins}) - UniProt ids for one peptide (I/L-insensitive). One row per protein.")
    public Stream<LookupRow> lookup(@Name("peptide") String peptide,
                                    @Name(value = "config", defaultValue = "{}") Map<String, Object> config) {
        return lookupOne(null, peptide, maxProteins(config));
    }

    @Procedure(name = "peptide.lookupList", mode = Mode.READ)
    @Description("peptide.lookupList([peptides], {maxProteins}) - UniProt ids for a list of peptides.")
    public Stream<LookupRow> lookupList(@Name("peptides") List<String> peptides,
                                        @Name(value = "config", defaultValue = "{}") Map<String, Object> config) {
        long max = maxProteins(config);
        return peptides.stream().flatMap(p -> lookupOne(null, p, max));
    }

    @Procedure(name = "peptide.lookupCsv", mode = Mode.READ)
    @Description("peptide.lookupCsv(file, {column, maxProteins}) - UniProt ids for every peptide of a CSV/TSV in the import dir; all other CSV columns (e.g. category control/exclusive) are returned in `row`.")
    public Stream<LookupRow> lookupCsv(@Name("file") String file,
                                       @Name(value = "config", defaultValue = "{}") Map<String, Object> config) {
        long max = maxProteins(config);
        return csvStream(file, config, (row, pep) -> lookupOne(row, pep, max));
    }

    @Procedure(name = "peptide.annotate", mode = Mode.READ)
    @Description("peptide.annotate(peptide, {thresholds:[1.0,0.8,0.5], types, propagateGo, maxProteins}) - LCA annotation of the matched proteins; modes swissprot and swissprot+trembl.")
    public Stream<AnnotationRow> annotate(@Name("peptide") String peptide,
                                          @Name(value = "config", defaultValue = "{}") Map<String, Object> config) {
        return annotateOne(null, peptide, config, annotator(config));
    }

    @Procedure(name = "peptide.annotateCsv", mode = Mode.READ)
    @Description("peptide.annotateCsv(file, {column, thresholds, types, propagateGo, maxProteins}) - LCA annotation for each peptide in a CSV/TSV; other columns returned in `row`.")
    public Stream<AnnotationRow> annotateCsv(@Name("file") String file,
                                             @Name(value = "config", defaultValue = "{}") Map<String, Object> config) {
        Annotator an = annotator(config);
        return csvStream(file, config, (row, pep) -> annotateOne(row, pep, config, an));
    }

    @UserFunction(name = "peptide.normalize")
    @Description("peptide.normalize(seq) - clean and map I->L (the key used by the index).")
    public String normalize(@Name("seq") String seq) {
        return Peptides.il(Peptides.clean(seq));
    }
}
