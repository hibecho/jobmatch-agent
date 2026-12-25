from app.ranking import tokens


def score(job, profile, query):
    known = {s.casefold() for s in profile.skills}
    title = set(tokens(job.title))
    wanted = list(dict.fromkeys(tokens(query)))
    dimensions = {}
    pending = []
    evidence = []
    for key, weight, requirements in (
        ("skills",40,job.skills), ("project",25,job.project_requirements), ("bonus",10,job.bonus),
        ("direction",20,wanted), ("preference",5,profile.preferences)):
        if not requirements:
            continue
        matched = []
        for term in requirements:
            if key == "project":
                ok = term.casefold() in {s.casefold() for s in profile.projects}
            elif key == "direction":
                ok = term in title
            elif key == "preference":
                ok = term.casefold() in (job.company+job.text()).casefold()
            else:
                ok = term.casefold() in known
            if ok:
                matched.append(term)
            else:
                pending.append(term)
        evidence.extend(matched)
        dimensions[key] = {"weight":weight, "points":100*len(matched)/len(requirements),
                           "matched":matched}
    total = sum(v["weight"] for v in dimensions.values())
    value = sum(v["points"]*v["weight"] for v in dimensions.values())
    return dict(job=job.model_dump(mode="json"),score=round(value/total,2) if total else None,
                details=dimensions,evidence=evidence,pending=pending,rule="v2",
                advice="建议核实："+"、".join(pending) if pending else "请核实招聘有效期与岗位原文")


def evaluate(jobs, profile, query):
    rows = [score(j,profile,query) for j in jobs]
    valid = [r for r in rows if r["details"].get("direction",{}).get("points")==100]
    return sorted(valid,key=lambda x:-x["score"])[:10]
