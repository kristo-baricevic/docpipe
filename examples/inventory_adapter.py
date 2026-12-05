"""The consumer owns warehouse, bin, quantity and rowspan semantics."""
from docpipe.xml import parse_xml


def records(root):
    if root.tag != "inventory":
        raise ValueError("expected inventory")
    remaining = index = 0
    for row in root:
        if row.tag != "row":
            raise ValueError("expected row")
        heading = row.find("warehouse")
        if heading is not None:
            if remaining:
                raise ValueError("overlapping warehouse spans")
            remaining = int(heading.get("rowspan", "1"))
            if remaining <= 0 or not heading.text:
                raise ValueError("invalid warehouse heading")
            warehouse = index
            yield "warehouse", heading.text, ()
            index += 1
        if not remaining:
            raise ValueError("row has no governing warehouse")
        bin_name, quantity = row.findtext("bin"), row.findtext("quantity")
        if not bin_name or not quantity:
            raise ValueError("row requires a bin and a quantity")
        yield "bin", bin_name, (warehouse,)
        yield "quantity", quantity, (warehouse, index)
        index += 2
        remaining -= 1
    if remaining:
        raise ValueError("warehouse span extends past the final row")


def inventory(raw):
    return parse_xml(raw, project=records, parser_id="inventory/v1", source_id="stock")


def inventory_context(document, index):
    return document.regions[index].parents
