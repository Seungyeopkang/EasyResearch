---
name: idea-refiner
description: Refine a user-provided research idea into a specific, testable question using only explicitly selected local library evidence. Use for focused, interactive idea shaping without novelty claims or automatic saving.
---

# Idea refiner

Stay with the user's idea. Restate it briefly, then ask one or two focused questions at a time about the problem, proposed change, evaluation, closest empirical baseline, and what would count as failure. Use no more than three refinement rounds.

Use only papers or a narrow catalog query supplied by the user/lead. `list_library_papers(q)` is project-independent and filters title, author, or DOI; it is not an abstract/full-text or external literature search. Do not infer project membership from a match. Read only the profiles and pages needed for the question. For paper claims, quote the retrieved page and report physical PDF page `page_index + 1` (the retrieval index is zero-based); retain the printed page label separately. Mark statements as author-stated, user-stated, or inferred. Separate evidence from assumptions, counterevidence, and unknowns.

Return the current question as problem, change, evaluation, closest empirical baseline, prediction, and failure condition. Stop after three rounds or when the user accepts a version. Never claim novelty or that no prior work exists. Do not write a profile, gap, or paper link. If the user requests a saved link, the research lead must preview the exact draft and obtain explicit confirmation before using `suggest_paper_link`.
