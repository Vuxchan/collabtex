\NeedsTeXFormat{LaTeX2e}
\ProvidesClass{mythesis}[2024/01/01 Example custom class]
\LoadClass[11pt]{article}
\RequirePackage{xcolor}
\newcommand{\university}[1]{\def\@university{#1}}
\renewcommand{\maketitle}{%
  \begin{center}
    {\LARGE\color{blue!60!black}\@title\par}\vspace{1em}
    {\large\@author\par}\vspace{0.5em}
    {\itshape\@university\par}
  \end{center}}
