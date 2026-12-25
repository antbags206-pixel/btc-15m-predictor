import json
from datetime import timedelta
import pandas as pd
import streamlit as st
from lab_paper import REPORT, LEDGER, scores, limit, dt, now

def render_lab():
    report = json.loads(REPORT.read_text())
    rows = json.loads(LEDGER.read_text()) if LEDGER.exists() else []
    st.subheader('Strategy Lab')
    st.caption('BTC · 15-minute windows · Paper only · No orders')
    venue = st.radio('Venue',['Kalshi','Polymarket'],horizontal=True)
    data = sorted([r for r in rows if r['platform']==venue],key=lambda r:r['observed_utc'])
    st.markdown('#### Latest checkpoint')
    if not data:
        st.info('Waiting for the first valid market snapshot. Missing checkpoints are never backfilled.')
    else:
        last = data[-1]
        stamp = dt(last['observed_utc'])
        fresh = now()<min(dt(last['target_utc']),stamp+timedelta(seconds=60))
        st.caption(f"{stamp:%b %d, %H:%M:%S} UTC · {15-last['minute']} min left at capture · {last['status']}")
        if not fresh:
            st.info('Past observation only. No current signal.')
        for key,c in last['calls'].items():
            if c['action']=='paper':
                st.write(f"{key} · Paper {c['side']} at {100*c['ask']:.1f}¢ · cap {100*c['cap']:.0f}¢")
        if not any(c['action']=='paper' for c in last['calls'].values()):
            st.write('Skipped · No rule cleared both filters and price checks.')
    st.markdown('#### Forward paper results')
    st.caption('One $1 contract per qualifying rule at the recorded ask plus 3¢ assumed costs. '
               'Fills are hypothetical. Rules can overlap, so compare them individually.')
    summary = []
    for (_,name),v in scores(data).items():
        summary.append({'Rule':name,'Trades':v['n'],'Win %':round(100*v['wins']/v['n'],1),
            'Net $':round(v['net'],3),'ROI %':round(100*v['net']/v['paid'],2),
            'Max drawdown $':round(v['drawdown'],3)})
    if summary:
        st.dataframe(pd.DataFrame(summary).sort_values(['Net $','Win %','Max drawdown $'],
                     ascending=[False,False,True]),hide_index=True)
    else:
        st.write('No qualifying trades with verified outcomes yet.')
    if data:
        with st.expander('Checkpoint history and skipped entries'):
            history = [{'UTC':r['observed_utc'],'Rule':name,'Action':c['action'],'Side':c['side'],
                'Ask $':c['ask'],'Cap $':c['cap'],'Status':r['status'],'Outcome':r.get('official_outcome')}
                for r in reversed(data) for name,c in r['calls'].items()]
            st.dataframe(history[:90],hide_index=True)
            st.download_button('Download history',pd.DataFrame(history).to_csv(index=False),
                               file_name=f'{venue}_paper.csv',mime='text/csv')
    st.divider()
    st.markdown('#### Historical BTC direction')
    st.caption(f"Dec 4–24, 2026 UTC · Coinbase · {report['tried']:,} combinations · "
               f"{report['windows']:,} complete windows · {report['skipped']} skipped")
    st.write('These tests use BTC prices only. They measure direction, not contract profit or official settlements.')
    minute = st.radio('Time left',[5,10],format_func=lambda x:f'{x} min',horizontal=True)
    rules = [r for r in report['rules'] if r['minute']==15-minute]
    total = report['splits'][2]
    st.caption(f"Following the leader in all {total} test windows scored {rules[0]['all_leader']/total:.1%}.")
    for rule in rules:
        n,h,b = rule['test']
        rate = f'{h/n:.1%}' if n else '—'
        with st.expander(f"{rule['id']} · {rate} · {h}/{n} correct",expanded=rule==rules[0]):
            st.write(('Follow' if rule['sign']==1 else 'Fade')+' the leader when all filters match.')
            st.write(' + '.join(rule['filters']))
            st.write(f"Same-window leader {b}/{n} · Coverage {n/total:.1%} · Paper cap {limit(rule)*100:.0f}¢")
            st.caption('Validation {1}/{0} correct'.format(*rule['validation']))
    with st.expander('How the lab works'):
        st.write('The first 60% screens rules. The next 20% ranks by accuracy with a small-sample penalty. '
                 'The last 20% tests the frozen shortlist. A large lead means at least two standard deviations '
                 'of one-minute price changes over the past 30 minutes. Very large means three. '
                 'M5 and M10 refer to minutes elapsed. The paper cap uses the lower Wilson bound '
                 'of validation accuracy (z = 2), less 3¢. This heuristic does not account for selecting '
                 'among thousands of rules. Forward tests use venue opening references and verified outcomes. '
                 'Delayed runs, missing prices and revised references can reduce coverage.')
