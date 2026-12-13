"""只把已对齐的同一笔收支或保本销量写成一段可直接引用的账。无网络、无文件写入。"""
import argparse
from decimal import Decimal, ROUND_CEILING, ROUND_HALF_UP, localcontext
import re
import sys


SCALES = {"": 0, "千": 3, "万": 4, "百万": 6, "千万": 7, "亿": 8, "十亿": 9, "万亿": 12}
CURRENCIES = ("元", "美元", "港元", "英镑", "欧元", "日元")
UNITS = {prefix + cur: (cur, power)
         for prefix, power in SCALES.items() for cur in CURRENCIES}


def report_unit(mode, currency, source_unit):
    # 旧命令里的币种不能证明原表以一个货币单位列数。
    if currency is not None and currency not in UNITS:
        raise ValueError("币种或单位不明。请核对表头。")
    if source_unit is None:
        if mode == "总额" and (currency is None or currency in CURRENCIES):
            raise ValueError("总额需核对表头，用 --unit 写全金额单位（如元、万元、美元、百万美元）。只给币种无法判断倍率。")
        source_unit = currency or "元"
    if source_unit not in UNITS:
        raise ValueError("无法确认金额单位。请同时保留倍率与币种，如万元、百万美元。")
    base, power = UNITS[source_unit]
    if currency is not None and currency not in (base, source_unit):
        raise ValueError("金额单位与币种冲突，不能混算。")
    return source_unit, base, power


def digits(n):
    s = format(n, "f")
    return s.rstrip("0").rstrip(".") if "." in s else s


def amount(text):
    if not re.fullmatch(r"[0-9]{1,14}(?:\.[0-9]{1,8})?", text):
        raise ValueError("每项用非负十进制原数，不能空缺，不要写算式或猜数。")
    return Decimal(text)


def costs(text, price, money, basis="销售额"):
    parts = text.split("+")
    if not 1 <= len(parts) <= 30:
        raise ValueError("请核对费用项。")
    value = Decimal(0)
    labels = []
    for part in parts:
        if part.endswith("%"):
            rate = amount(part[:-1])
            if price is None or rate > 100:
                raise ValueError("百分比只接受按同一销售额收取的费率。")
            value += price * rate / 100
            labels.append(basis + "的" + part)
        else:
            n = amount(part)
            value += n
            labels.append(money(n))
    return value, "、".join(labels)


def render(mode, args, currency=None, *, source_unit=None):
    denomination, base, power = report_unit(mode, currency, source_unit)

    def money(n):
        return digits(n) + denomination

    def balance(net):
        label = "还剩" if net > 0 else "还差"
        if not net:
            return "刚好抵平。"
        # 按基础货币的百分之一取整，避免把 0.01 百万美元当作一美分。
        rounded = abs(net).quantize(Decimal(1).scaleb(-power-2), rounding=ROUND_HALF_UP)
        if not rounded:
            return label + "不到0.01" + base + "。"
        result = label + ("约" if rounded != abs(net) else "") + money(rounded)
        if power and power != 8 and rounded.scaleb(power) >= 10**8:
            result += "（合" + digits(rounded.scaleb(power-8)) + "亿" + base + "）"
        return result + "。"

    with localcontext() as ctx:
        ctx.prec = 80
        if mode == "总额" and len(args) == 2:
            if "+" not in args[1]:
                raise ValueError("这里只有一项扣费。直接讲原数，不能凭它认定最终盈亏。")
            sales = amount(args[0])
            spent, items = costs(args[1], sales, money)
            return f"从销售额{money(sales)}里扣掉{items}，" + balance(sales - spent)
        if mode not in ("结余", "保本") or len(args) != 4:
            raise ValueError("用法见 --help。原文没给的费用别填成零。")
        label, price, variable, fixed = args
        match = re.fullmatch(r"([1-9][0-9]{0,10})?([一-鿿]{1,4})", label)
        if not match or (mode == "结余" and not match[1]):
            raise ValueError("结余要给已售数量和单位（如300件），保本给待核销量（如300件），没有才只给单位。")
        unit = match[2]
        price = amount(price)
        cost, items = costs(variable, price, money, "售价")
        overhead, fees = costs(fixed, None, money)
        margin = price - cost
        first = f"每{unit}按{money(price)}算，扣掉{items}，"
        first += ("剩" if margin >= 0 else "亏") + money(abs(margin)) + "。"
        if mode == "结余":
            if (cost == 0 and "+" not in fixed) or (overhead == 0 and "+" not in variable):
                raise ValueError("只有一项扣费。请直接讲原数。")
            qty = int(match[1])
            lead = f"这{label}的销售额是{money(qty * price)}。"
            final = "再扣掉" + fees + "，" if overhead else "只算这些费用，"
            return lead + first + final + balance(qty * margin - overhead)
        if overhead <= 0:
            raise ValueError("请核对要覆盖的固定开支。")
        at_volume = ""
        if match[1]:
            at_volume = label + balance(int(match[1]) * margin - overhead)
        if margin <= 0:
            return first + f"销量再高也付不起{money(overhead)}固定开支。" + at_volume
        minimum = int((overhead / margin).to_integral_value(rounding=ROUND_CEILING))
        gap = overhead - (minimum - 1) * margin
        assert gap > 0 and minimum * margin >= overhead
        target = (f"要覆盖{money(overhead)}固定开支，至少需要{minimum}{unit}，"
                  + balance(minimum * margin - overhead))
        if match[1] and int(match[1]) == minimum:
            return first + target
        return first + target + (at_volume or f"{minimum - 1}{unit}还差{money(gap)}。")


class Once(argparse.Action):
    def __call__(self, parser, namespace, values, option_string=None):
        if getattr(namespace, self.dest) is not None:
            parser.error("同一笔账只能指定一次金额单位和币种。")
        setattr(namespace, self.dest, values)


def main():
    p = argparse.ArgumentParser(description=__doc__, allow_abbrev=False, epilog=(
        "总额 销售额 各项扣费 --unit 原表单位 | 结余 数量带单位 单价 每份扣费 另扣金额 | 保本 待核销量或单位 单价 每份扣费 固定开支。"
        "同类费用用+连接，例如 6.30+1+5%。百分比按销售额计。单位、币种、时期要一致。"))
    p.add_argument("mode", choices=("总额", "结余", "保本"))
    p.add_argument("values", nargs="+")
    p.add_argument("--unit", action=Once, help="原表完整金额单位，如元、万元、千港元、百万美元、亿美元。总额必填。")
    p.add_argument("--currency", action=Once, help="兼容旧币种参数。总额仍须确认原表单位。")
    if len(sys.argv) == 1:
        p.print_help()
        return
    # 部分宿主给整行参数加引号。仅按空白拆开，仍逐项校验。
    ns = p.parse_args([word for arg in sys.argv[1:] for word in arg.split()])
    try:
        paragraph = render(ns.mode, ns.values, ns.currency, source_unit=ns.unit)
        print("以下是完整账目。核准输入后，只问账就只发下一行，不加开头、复述或评语。")
        print(paragraph)
    except ValueError as exc:
        p.error(str(exc))


if __name__ == "__main__":
    main()
