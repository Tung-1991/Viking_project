from ..rules.business import StaticRuleParameters


def whipsaw_preview_key(symbol, mode, parameters):
    params = StaticRuleParameters.from_dict(parameters)
    return (str(symbol).strip().upper(), str(mode).upper(), params.buy_ema_fast, params.buy_ema_slow,
            params.whipsaw_x, params.whipsaw_n, params.whipsaw_enabled, params.buy_signal_use_ema)
