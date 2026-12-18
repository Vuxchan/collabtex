import { StreamLanguage, LanguageSupport, foldService, indentUnit } from "@codemirror/language";
import { stex } from "@codemirror/legacy-modes/mode/stex";
import { snippetCompletion, type Completion, type CompletionContext, type CompletionResult } from "@codemirror/autocomplete";
import type { EditorState } from "@codemirror/state";

const latexLanguage = StreamLanguage.define({
  ...stex,
  languageData: { commentTokens: { line: "%" }, closeBrackets: { brackets: ["(", "[", "{", "$"] } },
});

/** Fold \begin{env}...\end{env} blocks and sectioning commands. */
const latexFold = foldService.of((state: EditorState, lineStart: number) => {
  const line = state.doc.lineAt(lineStart);
  const begin = /\\begin\{([^}]+)\}/.exec(line.text);
  if (begin && !line.text.includes(`\\end{${begin[1]}}`)) {
    const env = begin[1];
    let depth = 0;
    for (let n = line.number + 1; n <= state.doc.lines; n++) {
      const t = state.doc.line(n).text;
      if (t.includes(`\\begin{${env}}`)) depth++;
      if (t.includes(`\\end{${env}}`)) {
        if (depth === 0) return n > line.number + 0 ? { from: line.to, to: state.doc.line(n - 1).to } : null;
        depth--;
      }
    }
    return null;
  }
  const sec = /^\s*\\(part|chapter|section|subsection|subsubsection)\*?\{/.exec(line.text);
  if (sec) {
    const levels = ["part", "chapter", "section", "subsection", "subsubsection"];
    const lvl = levels.indexOf(sec[1]);
    let end = state.doc.lines;
    for (let n = line.number + 1; n <= state.doc.lines; n++) {
      const m = /^\s*\\(part|chapter|section|subsection|subsubsection)\*?\{/.exec(state.doc.line(n).text);
      if ((m && levels.indexOf(m[1]) <= lvl) || /^\s*\\end\{document\}/.test(state.doc.line(n).text)) {
        end = n - 1;
        break;
      }
    }
    if (end > line.number) return { from: line.to, to: state.doc.line(end).to };
  }
  return null;
});

const COMMANDS: [string, string][] = [
  ["section", "Section heading"], ["subsection", "Subsection heading"], ["subsubsection", "Subsubsection"], ["chapter", "Chapter"],
  ["paragraph", "Paragraph heading"], ["part", "Part"], ["label", "Label for references"], ["ref", "Reference"], ["eqref", "Equation reference"],
  ["pageref", "Page reference"], ["autoref", "Auto reference (hyperref)"], ["cref", "Clever reference"], ["cite", "Citation"], ["citep", "Parenthetical citation"],
  ["citet", "Textual citation"], ["textcite", "BibLaTeX textual cite"], ["parencite", "BibLaTeX paren cite"], ["footnote", "Footnote"],
  ["textbf", "Bold"], ["textit", "Italic"], ["emph", "Emphasis"], ["underline", "Underline"], ["texttt", "Monospace"], ["textsc", "Small caps"],
  ["textsf", "Sans-serif"], ["mathbf", "Bold math"], ["mathrm", "Roman math"], ["mathcal", "Calligraphic"], ["mathbb", "Blackboard bold"],
  ["frac", "Fraction"], ["sqrt", "Square root"], ["sum", "Summation"], ["int", "Integral"], ["prod", "Product"], ["lim", "Limit"], ["infty", "Infinity"],
  ["alpha", "α"], ["beta", "β"], ["gamma", "γ"], ["delta", "δ"], ["epsilon", "ε"], ["varepsilon", "ε"], ["theta", "θ"], ["lambda", "λ"], ["mu", "μ"],
  ["pi", "π"], ["sigma", "σ"], ["phi", "φ"], ["omega", "ω"], ["Delta", "Δ"], ["Sigma", "Σ"], ["Omega", "Ω"], ["partial", "∂"], ["nabla", "∇"],
  ["cdot", "·"], ["times", "×"], ["leq", "≤"], ["geq", "≥"], ["neq", "≠"], ["approx", "≈"], ["rightarrow", "→"], ["Rightarrow", "⇒"], ["in", "∈"],
  ["usepackage", "Load a package"], ["documentclass", "Document class"], ["input", "Input file"], ["include", "Include file"], ["includegraphics", "Insert image"],
  ["caption", "Caption"], ["centering", "Center content"], ["item", "List item"], ["maketitle", "Title block"], ["tableofcontents", "Table of contents"],
  ["bibliography", "BibTeX bibliography"], ["bibliographystyle", "BibTeX style"], ["addbibresource", "BibLaTeX resource"], ["printbibliography", "BibLaTeX bibliography"],
  ["newcommand", "Define a command"], ["renewcommand", "Redefine a command"], ["hline", "Horizontal rule"], ["toprule", "booktabs top rule"],
  ["midrule", "booktabs mid rule"], ["bottomrule", "booktabs bottom rule"], ["vspace", "Vertical space"], ["hspace", "Horizontal space"],
  ["newpage", "New page"], ["clearpage", "Clear page"], ["noindent", "No indent"], ["today", "Today's date"], ["LaTeX", "LaTeX logo"],
  ["title", "Document title"], ["author", "Document author"], ["date", "Document date"], ["url", "URL"], ["href", "Hyperlink"], ["draw", "TikZ draw"],
  ["node", "TikZ node"], ["addplot", "PGFPlots plot"], ["setmainfont", "fontspec main font"], ["text", "Text in math"], ["left", "Left delimiter"], ["right", "Right delimiter"],
];

const ENVIRONMENTS = [
  "document", "abstract", "figure", "table", "tabular", "itemize", "enumerate", "description", "equation", "equation*", "align", "align*",
  "gather", "multline", "split", "cases", "matrix", "pmatrix", "bmatrix", "center", "flushleft", "flushright", "quote", "verbatim", "minipage",
  "theorem", "lemma", "proof", "definition", "tikzpicture", "axis", "frame", "block", "columns", "column", "thebibliography", "lstlisting", "subfigure",
];

const SNIPPETS: Completion[] = [
  snippetCompletion("\\begin{figure}[ht]\n\t\\centering\n\t\\includegraphics[width=0.8\\textwidth]{${file}}\n\t\\caption{${caption}}\n\t\\label{fig:${label}}\n\\end{figure}", { label: "\\figure", detail: "Figure environment", type: "keyword" }),
  snippetCompletion("\\begin{table}[ht]\n\t\\centering\n\t\\begin{tabular}{${cc}}\n\t\t${} \\\\\n\t\\end{tabular}\n\t\\caption{${caption}}\n\t\\label{tab:${label}}\n\\end{table}", { label: "\\table", detail: "Table environment", type: "keyword" }),
  snippetCompletion("\\begin{equation}\n\t${}\n\t\\label{eq:${label}}\n\\end{equation}", { label: "\\equation", detail: "Numbered equation", type: "keyword" }),
  snippetCompletion("\\begin{itemize}\n\t\\item ${}\n\\end{itemize}", { label: "\\itemize", detail: "Bulleted list", type: "keyword" }),
  snippetCompletion("\\begin{enumerate}\n\t\\item ${}\n\\end{enumerate}", { label: "\\enumerate", detail: "Numbered list", type: "keyword" }),
  snippetCompletion("\\frac{${num}}{${den}}", { label: "\\frac", detail: "Fraction", type: "function", boost: 5 }),
  snippetCompletion("\\section{${title}}\\label{sec:${label}}", { label: "\\section", detail: "Section with label", type: "function", boost: 5 }),
];

function commandCompletions(): Completion[] {
  const out: Completion[] = COMMANDS.map(([c, d]) => ({ label: "\\" + c, detail: d, type: "function" }));
  out.push(...SNIPPETS);
  for (const env of ENVIRONMENTS) {
    out.push(snippetCompletion(`\\begin{${env}}\n\t\${}\n\\end{${env}}`, { label: `\\begin{${env}}`, detail: "environment", type: "keyword" }));
  }
  return out;
}

const ALL_COMMANDS = commandCompletions();

export interface ProjectSymbols {
  labels: string[];
  citations: string[];
  files: string[];
}

/** Completion source: LaTeX commands, environments, and project-aware \ref/\cite/\input arguments. */
export function latexCompletions(getSymbols: () => ProjectSymbols) {
  return (ctx: CompletionContext): CompletionResult | null => {
    const arg = ctx.matchBefore(/\\(\w*ref|cite\w*|textcite|parencite|autocite|input|include|includegraphics|begin|end|usepackage)(\[[^\]]*\])?\{[^}]*$/);
    if (arg) {
      const brace = arg.text.lastIndexOf("{");
      const cmd = /\\(\w+)/.exec(arg.text)![1];
      const from = arg.from + brace + 1;
      const tail = arg.text.slice(brace + 1);
      const commaFrom = cmd.startsWith("cite") || cmd.endsWith("cite") ? from + tail.lastIndexOf(",") + 1 : from;
      const sym = getSymbols();
      let options: Completion[] = [];
      if (cmd.endsWith("ref")) options = sym.labels.map((l) => ({ label: l, type: "variable" }));
      else if (cmd.includes("cite")) options = sym.citations.map((c) => ({ label: c, type: "constant" }));
      else if (cmd === "input" || cmd === "include") options = sym.files.filter((f) => f.endsWith(".tex")).map((f) => ({ label: f.replace(/\.tex$/, ""), type: "text" }));
      else if (cmd === "includegraphics") options = sym.files.filter((f) => /\.(png|jpe?g|pdf|eps|svg)$/i.test(f)).map((f) => ({ label: f, type: "text" }));
      else if (cmd === "begin" || cmd === "end") options = ENVIRONMENTS.map((e) => ({ label: e, type: "keyword" }));
      else if (cmd === "usepackage") options = ["amsmath", "amssymb", "graphicx", "hyperref", "booktabs", "tikz", "pgfplots", "biblatex", "natbib", "geometry", "xcolor", "fontspec", "babel", "listings", "siunitx", "cleveref", "subcaption", "float", "enumitem", "microtype"].map((p) => ({ label: p, type: "namespace" }));
      return { from: commaFrom, options, validFor: /^[^},]*$/ };
    }
    const word = ctx.matchBefore(/\\[a-zA-Z]*/);
    if (!word || (word.from === word.to && !ctx.explicit)) return null;
    return { from: word.from, options: ALL_COMMANDS, validFor: /^\\[a-zA-Z{}*]*$/ };
  };
}

export function extractSymbols(texts: { path: string; content: string }[], files: string[]): ProjectSymbols {
  const labels = new Set<string>();
  const citations = new Set<string>();
  for (const { path, content } of texts) {
    if (path.endsWith(".bib")) {
      for (const m of content.matchAll(/@\w+\s*\{\s*([^,\s]+)\s*,/g)) citations.add(m[1]);
    } else {
      for (const m of content.matchAll(/\\label\{([^}]+)\}/g)) labels.add(m[1]);
      for (const m of content.matchAll(/\\bibitem(?:\[[^\]]*\])?\{([^}]+)\}/g)) citations.add(m[1]);
    }
  }
  return { labels: [...labels].sort(), citations: [...citations].sort(), files };
}

export function latex(): LanguageSupport {
  return new LanguageSupport(latexLanguage, [latexFold, indentUnit.of("  ")]);
}

export function languageForFile(name: string): LanguageSupport | null {
  return /\.(tex|sty|cls|bib|ltx|dtx|bbx|cbx|tikz|clo|def)$/i.test(name) ? latex() : null;
}
