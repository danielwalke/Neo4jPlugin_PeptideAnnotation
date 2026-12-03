// Run with:  docker exec -i kg_8044 cypher-shell --format plain < examples/queries.cypher
// (CSV files are read from the container's import dir: /var/lib/neo4j/import = /mnt/vdd/daniel/peptide_import)

// 1) one peptide -> UniProt IDs (I/L-insensitive: e.g. LNVNEFIEK and INVNEFLEK give the same result)
CALL peptide.lookup('TGLSDTDTDNER')
YIELD peptide, peptide_il, protein_id, reviewed, name, n_proteins
RETURN peptide, peptide_il, protein_id, reviewed, name, n_proteins;

// 2) a list of peptides
CALL peptide.lookupList(['TGLSDTDTDNER', 'PEPTIDEZZZZK'])
YIELD peptide, protein_id, reviewed
RETURN peptide, protein_id, reviewed;

// 3) a CSV file (extra columns such as `category` come back in `row`)
CALL peptide.lookupCsv('example_small.csv')
YIELD row, peptide_il, protein_id, reviewed, n_proteins
RETURN row.category AS category, peptide_il, protein_id, reviewed, n_proteins;

// 4) number of matched proteins per peptide of a CSV (Swiss-Prot vs TrEMBL)
CALL peptide.lookupCsv('example_small.csv')
YIELD row, peptide_il, protein_id, reviewed
RETURN row.category AS category, peptide_il,
       count(protein_id) AS proteins,
       sum(CASE WHEN reviewed THEN 1 ELSE 0 END) AS swissprot
ORDER BY category, peptide_il;

// 5) LCA re-annotation of one peptide, summarised: how many annotations of each type survive
//    at 100% / 80% / 50%, separately for Swiss-Prot-only and Swiss-Prot+TrEMBL
CALL peptide.annotate('TGLSDTDTDNER')
YIELD mode, threshold, n_proteins, annotation_type, annotation_id
RETURN mode, threshold, n_proteins, annotation_type, count(annotation_id) AS annotations
ORDER BY mode, threshold DESC, annotation_type;

// 5b) the same peptide, the actual annotations at 100% (Swiss-Prot only)
CALL peptide.annotate('TGLSDTDTDNER', {thresholds: [1.0]})
YIELD mode, annotation_type, annotation_id, annotation_name, n_support, n_proteins
WHERE mode = 'swissprot' AND annotation_id IS NOT NULL
RETURN annotation_type, annotation_id, annotation_name, n_support, n_proteins
LIMIT 15;

// 6) LCA re-annotation of a CSV: only GO + InterPro, 80% threshold (first 25 rows shown;
//    add propagateGo: true to also count GO parent terms via IS_A)
CALL peptide.annotateCsv('example_small.csv', {thresholds: [0.8], types: ['GO','InterPro']})
YIELD row, peptide_il, mode, n_proteins, annotation_type, annotation_id, annotation_name, support
WHERE annotation_id IS NOT NULL
RETURN row.category AS category, peptide_il, mode, n_proteins, annotation_type, annotation_id, annotation_name, support
ORDER BY category, peptide_il, mode, annotation_type, annotation_id
LIMIT 25;

// 7) summary: how many annotations per peptide survive at each threshold (swissprot+trembl)
CALL peptide.annotateCsv('example_small.csv')
YIELD row, peptide_il, mode, threshold, annotation_id
WHERE mode = 'swissprot+trembl'
RETURN row.category AS category, peptide_il, threshold, count(annotation_id) AS annotations
ORDER BY category, peptide_il, threshold DESC;

// 8) the 202-peptide test file (150 as-is, 50 I/L-swapped, 2 not in the DB)
CALL peptide.lookupCsv('example_202_peptides.tsv')
YIELD row, protein_id
RETURN row.group AS grp, count(DISTINCT row.peptide) AS peptides, count(protein_id) AS peptide_protein_rows;

// 9) normalisation helper (clean + I->L; this is the key the index uses)
RETURN peptide.normalize('tglsdtdtdner(ox)') AS key;
