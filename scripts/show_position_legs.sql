SELECT leg_id,
       position_id,
       symbol,
       side,
       entry_price,
       quantity,
       exit_price,
       realized_pnl,
       unrealized_pnl,
       status,
       expected_entry_price,
       expected_exit_price,
       expected_pnl
FROM public.position_legs
LIMIT 100;