SELECT position_id,
       strategy_type,
       entry_time,
       close_time,
       status,
       total_realized_pnl,
       total_unrealized_pnl,
       metadata,
       total_expected_pnl
FROM public.positions
LIMIT 100;