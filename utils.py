from app import db
from models import Round, RoundParticipation, Score, Contestant, Category, Division, RoundCategory, User, SystemSettings
from sqlalchemy import func
import csv
import io
from datetime import datetime

def calculate_round_results(round_id):
    """Calculate total scores and rankings for a round"""
    round_obj = Round.query.get(round_id)
    if not round_obj:
        return False

    # Get all contestants participating in this round
    participations = RoundParticipation.query.filter_by(round_id=round_id).all()

    for participation in participations:
        # Calculate total weighted score for this contestant across all categories
        total_score = db.session.query(func.sum(Score.weighted_score)).filter_by(
            contestant_id=participation.contestant_id
        ).join(Score.round_category).filter_by(round_id=round_id).scalar() or 0.0

        participation.total_score = total_score

    db.session.commit()

    # Calculate rankings within each division
    divisions = Division.query.filter_by(is_active=True).all()

    for division in divisions:
        # Get participations for this division, ordered by total score
        division_participations = db.session.query(RoundParticipation).join(Contestant).filter(
            RoundParticipation.round_id == round_id,
            Contestant.division_id == division.id
        ).order_by(RoundParticipation.total_score.desc()).all()

        # Assign rankings
        for rank, participation in enumerate(division_participations, 1):
            participation.rank = rank

    db.session.commit()
    return True

def advance_contestants(round_id, top_n):
    """Advance top N contestants from each division to the next round"""
    current_round = Round.query.get(round_id)
    if not current_round:
        return False

    # Find or create next round
    next_round = Round.query.filter_by(round_number=current_round.round_number + 1).first()
    if not next_round:
        return False

    divisions = Division.query.filter_by(is_active=True).all()

    for division in divisions:
        # Get top N contestants from this division
        top_contestants = db.session.query(RoundParticipation).join(Contestant).filter(
            RoundParticipation.round_id == round_id,
            Contestant.division_id == division.id,
            RoundParticipation.rank <= top_n
        ).all()

        # Add them to next round
        for participation in top_contestants:
            # Check if already in next round
            existing = RoundParticipation.query.filter_by(
                round_id=next_round.id,
                contestant_id=participation.contestant_id
            ).first()

            if not existing:
                next_participation = RoundParticipation(
                    round_id=next_round.id,
                    contestant_id=participation.contestant_id,
                    advanced_from_previous=True
                )
                db.session.add(next_participation)

    db.session.commit()
    return True

def export_to_csv(round_id, division_id=None):
    """Export round results to CSV format"""
    output = io.StringIO()
    writer = csv.writer(output)

    # Get round info
    round_obj = Round.query.get(round_id)
    if not round_obj:
        return ""

    # Write header
    writer.writerow([f"Results for {round_obj.name}"])
    writer.writerow([f"Generated on: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}"])
    writer.writerow([])

    # Get results
    query = db.session.query(RoundParticipation).join(Contestant).filter(
        RoundParticipation.round_id == round_id
    )

    if division_id:
        query = query.filter(Contestant.division_id == division_id)

    results = query.order_by(Contestant.division_id, RoundParticipation.rank).all()

    if results:
        # Write column headers
        writer.writerow(['Rank', 'Contestant Number', 'Contestant Name', 'Division', 'Total Score'])

        # Write data
        for result in results:
            division_name = result.contestant.division.name
            contestant_number = f"{division_name} #{result.contestant.number}"

            writer.writerow([
                result.rank,
                contestant_number,
                result.contestant.name,
                division_name,
                f"{result.total_score:.2f}"
            ])

    return output.getvalue()

def export_to_pdf(round_id, division_id=None):
    """Export round results to PDF format using WeasyPrint with gender-separated rankings"""
    try:
        from weasyprint import HTML, CSS
        from weasyprint.text.fonts import FontConfiguration
    except ImportError:
        # Fallback if WeasyPrint is not available
        return export_to_csv(round_id, division_id).encode('utf-8')

    # Get round info
    round_obj = Round.query.get(round_id)
    if not round_obj:
        return b""

    title = f"{round_obj.name} - Summary Report"

    # Get all participations for ranking calculations
    all_participations = RoundParticipation.query.filter_by(round_id=round_id).join(Contestant).all()

    # Group by division (Male/Female) and calculate rankings
    male_contestants = []
    female_contestants = []

    for participation in all_participations:
        div_name = participation.contestant.division.name.lower()
        if 'male' in div_name and 'female' not in div_name:
            male_contestants.append(participation)
        elif 'female' in div_name:
            female_contestants.append(participation)

    # Sort by total score and assign ranks
    male_contestants.sort(key=lambda x: x.total_score or 0, reverse=True)
    female_contestants.sort(key=lambda x: x.total_score or 0, reverse=True)

    for idx, contestant in enumerate(male_contestants):
        contestant.gender_rank = idx + 1
    for idx, contestant in enumerate(female_contestants):
        contestant.gender_rank = idx + 1

    # Get category rankings by gender
    active_round_categories = RoundCategory.query.filter_by(round_id=round_id).join(Category).filter(Category.is_active==True).order_by(Category.order).all()

    # Get scoring method from settings
    scoring_method = SystemSettings.get_setting('scoring_method', 'average_score')

    # Get all judges for rank calculation
    all_judges = db.session.query(User).filter(
        User.role == 'judge',
        User.is_active == True,
        User.id.in_(
            db.session.query(Score.judge_id).filter(
                Score.round_category_id.in_([rc.id for rc in active_round_categories]),
                Score.is_submitted == True
            ).distinct()
        )
    ).all()

    # Calculate scores for each category
    for rc in active_round_categories:
        male_category_scores = []
        female_category_scores = []

        # Calculate male scores for this category
        for participation in male_contestants:
            contestant_scores = Score.query.filter_by(
                contestant_id=participation.contestant_id,
                round_category_id=rc.id,
                is_submitted=True
            ).all()

            if contestant_scores:
                if scoring_method == 'average_rank':
                    total_rank = 0
                    judge_count = 0

                    for judge in all_judges:
                        judge_scores = Score.query.filter_by(
                            judge_id=judge.id,
                            round_category_id=rc.id,
                            is_submitted=True
                        ).order_by(Score.raw_score.desc()).all()

                        for rank, score in enumerate(judge_scores, 1):
                            if score.contestant_id == participation.contestant_id:
                                total_rank += rank
                                judge_count += 1
                                break

                    if judge_count > 0:
                        avg_score = total_rank / judge_count
                        weighted_score = avg_score * rc.category.weight
                    else:
                        avg_score = 999
                        weighted_score = avg_score * rc.category.weight

                elif scoring_method == 'total_score':
                    avg_score = sum(s.raw_score for s in contestant_scores)
                    weighted_score = sum(s.weighted_score for s in contestant_scores)
                else:  # average_score (default)
                    avg_score = sum(s.raw_score for s in contestant_scores) / len(contestant_scores)
                    weighted_score = sum(s.weighted_score for s in contestant_scores) / len(contestant_scores)

                male_category_scores.append({
                    'participation': participation,
                    'score': avg_score,
                    'weighted_score': weighted_score
                })

        # Calculate female scores for this category
        for participation in female_contestants:
            contestant_scores = Score.query.filter_by(
                contestant_id=participation.contestant_id,
                round_category_id=rc.id,
                is_submitted=True
            ).all()

            if contestant_scores:
                if scoring_method == 'average_rank':
                    total_rank = 0
                    judge_count = 0

                    for judge in all_judges:
                        judge_scores = Score.query.filter_by(
                            judge_id=judge.id,
                            round_category_id=rc.id,
                            is_submitted=True
                        ).order_by(Score.raw_score.desc()).all()

                        for rank, score in enumerate(judge_scores, 1):
                            if score.contestant_id == participation.contestant_id:
                                total_rank += rank
                                judge_count += 1
                                break

                    if judge_count > 0:
                        avg_score = total_rank / judge_count
                        weighted_score = avg_score * rc.category.weight
                    else:
                        avg_score = 999
                        weighted_score = avg_score * rc.category.weight

                elif scoring_method == 'total_score':
                    avg_score = sum(s.raw_score for s in contestant_scores)
                    weighted_score = sum(s.weighted_score for s in contestant_scores)
                else:  # average_score (default)
                    avg_score = sum(s.raw_score for s in contestant_scores) / len(contestant_scores)
                    weighted_score = sum(s.weighted_score for s in contestant_scores) / len(contestant_scores)

                female_category_scores.append({
                    'participation': participation,
                    'score': avg_score,
                    'weighted_score': weighted_score
                })

    # Calculate final overall rankings
    male_final_rankings = []
    female_final_rankings = []

    for participation in male_contestants:
        total_score = 0
        total_weighted_score = 0
        category_count = 0

        for rc in active_round_categories:
            contestant_scores = Score.query.filter_by(
                contestant_id=participation.contestant_id,
                round_category_id=rc.id,
                is_submitted=True
            ).all()

            if contestant_scores:
                if scoring_method == 'average_rank':
                    total_rank = 0
                    judge_count = 0

                    for judge in all_judges:
                        judge_scores = Score.query.filter_by(
                            judge_id=judge.id,
                            round_category_id=rc.id,
                            is_submitted=True
                        ).order_by(Score.raw_score.desc()).all()

                        for rank, score in enumerate(judge_scores, 1):
                            if score.contestant_id == participation.contestant_id:
                                total_rank += rank
                                judge_count += 1
                                break

                    if judge_count > 0:
                        category_score = total_rank / judge_count
                        category_weighted = category_score * rc.category.weight
                    else:
                        category_score = 999
                        category_weighted = category_score * rc.category.weight

                elif scoring_method == 'total_score':
                    category_score = sum(s.raw_score for s in contestant_scores)
                    category_weighted = sum(s.weighted_score for s in contestant_scores)
                else:  # average_score (default)
                    category_score = sum(s.raw_score for s in contestant_scores) / len(contestant_scores)
                    category_weighted = sum(s.weighted_score for s in contestant_scores) / len(contestant_scores)

                total_score += category_score
                total_weighted_score += category_weighted
                category_count += 1

        if category_count > 0:
            if scoring_method == 'average_score':
                final_score = total_score / category_count
                final_weighted = total_weighted_score / category_count
            else:  # total_score or average_rank
                final_score = total_score
                final_weighted = total_weighted_score

            male_final_rankings.append({
                'participation': participation,
                'final_score': final_score,
                'final_weighted_score': final_weighted
            })

    for participation in female_contestants:
        total_score = 0
        total_weighted_score = 0
        category_count = 0

        for rc in active_round_categories:
            contestant_scores = Score.query.filter_by(
                contestant_id=participation.contestant_id,
                round_category_id=rc.id,
                is_submitted=True
            ).all()

            if contestant_scores:
                if scoring_method == 'average_rank':
                    total_rank = 0
                    judge_count = 0

                    for judge in all_judges:
                        judge_scores = Score.query.filter_by(
                            judge_id=judge.id,
                            round_category_id=rc.id,
                            is_submitted=True
                        ).order_by(Score.raw_score.desc()).all()

                        for rank, score in enumerate(judge_scores, 1):
                            if score.contestant_id == participation.contestant_id:
                                total_rank += rank
                                judge_count += 1
                                break

                    if judge_count > 0:
                        category_score = total_rank / judge_count
                        category_weighted = category_score * rc.category.weight
                    else:
                        category_score = 999
                        category_weighted = category_score * rc.category.weight

                elif scoring_method == 'total_score':
                    category_score = sum(s.raw_score for s in contestant_scores)
                    category_weighted = sum(s.weighted_score for s in contestant_scores)
                else:  # average_score (default)
                    category_score = sum(s.raw_score for s in contestant_scores) / len(contestant_scores)
                    category_weighted = sum(s.weighted_score for s in contestant_scores) / len(contestant_scores)

                total_score += category_score
                total_weighted_score += category_weighted
                category_count += 1

        if category_count > 0:
            if scoring_method == 'average_score':
                final_score = total_score / category_count
                final_weighted = total_weighted_score / category_count
            else:  # total_score or average_rank
                final_score = total_score
                final_weighted = total_weighted_score

            female_final_rankings.append({
                'participation': participation,
                'final_score': final_score,
                'final_weighted_score': final_weighted
            })

    # Sort final rankings (ascending for ranks, descending for scores)
    if scoring_method == 'average_rank':
        male_final_rankings.sort(key=lambda x: x['final_score'])  # Lower rank is better
        female_final_rankings.sort(key=lambda x: x['final_score'])
    else:
        male_final_rankings.sort(key=lambda x: x['final_score'], reverse=True)  # Higher score is better
        female_final_rankings.sort(key=lambda x: x['final_score'], reverse=True)


    # Generate HTML with professional styling matching your image
    html_content = f"""
    <!DOCTYPE html>
    <html>
    <head>
        <meta charset="utf-8">
        <title>{title}</title>
        <style>
            body {{ 
                font-family: Arial, sans-serif; 
                margin: 15px; 
                font-size: 12px;
                background-color: white;
                line-height: 1.3;
            }}
            .header {{ 
                text-align: center; 
                margin-bottom: 20px; 
                padding-bottom: 10px;
                border-bottom: 2px solid #333;
            }}
            .header h1 {{ 
                color: #000; 
                margin-bottom: 8px; 
                font-size: 18px;
                font-weight: bold;
            }}
            .generated-date {{
                color: #666; 
                font-size: 10px;
                margin-bottom: 15px;
            }}
            .section {{ 
                margin-bottom: 20px; 
                page-break-inside: avoid; 
            }}
            .section-title {{ 
                color: #000; 
                font-size: 14px; 
                font-weight: bold;
                margin-bottom: 8px;
                margin-top: 15px;
                padding: 8px;
                border-radius: 4px;
                text-align: center;
            }}
            .male-section .section-title {{
                background-color: #e3f2fd;
                color: #1565c0;
                border: 1px solid #1976d2;
            }}
            .female-section .section-title {{
                background-color: #fce4ec;
                color: #c2185b;
                border: 1px solid #e91e63;
            }}
            .compact-table {{ 
                width: 100%; 
                border-collapse: collapse; 
                margin: 8px 0;
                border: 1px solid #000;
                font-size: 10px;
            }}
            .male-section .compact-table th {{ 
                background-color: #1976d2; 
                color: white;
                font-weight: bold; 
                font-size: 10px;
                padding: 6px;
                text-align: center;
                border: 1px solid #000;
            }}
            .female-section .compact-table th {{ 
                background-color: #e91e63; 
                color: white;
                font-weight: bold; 
                font-size: 10px;
                padding: 6px;
                text-align: center;
                border: 1px solid #000;
            }}
            .compact-table td {{ 
                padding: 4px 6px;
                text-align: center;
                border: 1px solid #000;
                font-size: 10px;
            }}
            .compact-table tr:nth-child(even) td {{ 
                background-color: #f8f9fa; 
            }}
            .compact-table tr:nth-child(odd) td {{ 
                background-color: white; 
            }}
            .rank-1 {{ background-color: #fff3cd !important; font-weight: bold; }}
            .rank-2 {{ background-color: #f8f9fa !important; font-weight: bold; }}
            .rank-3 {{ background-color: #f5c6cb !important; font-weight: bold; }}
            .two-column {{
                display: flex;
                gap: 15px;
                margin-bottom: 20px;
            }}
            .column {{
                flex: 1;
            }}
            .signatures {{ 
                margin-top: 30px; 
                page-break-inside: avoid;
            }}
            .signature-line {{ 
                border-bottom: 1px solid #000; 
                width: 180px; 
                height: 18px;
                display: inline-block;
                margin-right: 15px;
                margin-bottom: 4px;
            }}
            .signature-label {{ 
                font-size: 10px;
                color: #000;
                margin-bottom: 12px;
            }}
            @page {{ 
                size: A4; 
                margin: 12mm;
            }}
            .page-break {{ 
                page-break-before: always; 
            }}
            .avoid-break {{ 
                page-break-inside: avoid; 
            }}
            .space-efficient {{
                margin-bottom: 15px;
            }}
        </style>
    </head>
    <body>
        <div class="header">
            <h1>{title}</h1>
            <div class="generated-date">Generated on: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}</div>
        </div>
    """

    # Overall Rankings - Use two-column layout if both divisions have contestants
    if male_contestants and female_contestants:
        html_content += """
        <div class="section space-efficient">
            <div style="text-align: center; font-size: 16px; font-weight: bold; margin-bottom: 15px; color: #333;">
                OVERALL RANKINGS BY DIVISION
            </div>
            <div class="two-column">
                <div class="column male-section">
                    <div class="section-title">MALE DIVISION RANKINGS</div>
                    <table class="compact-table">
                        <thead>
                            <tr>
                                <th style="width: 15%;">Rank</th>
                                <th style="width: 55%;">Contestant</th>
                                <th style="width: 30%;">Score</th>
                            </tr>
                        </thead>
                        <tbody>
        """

        for contestant in male_final_rankings:
            contestant_name = f"#{contestant['participation'].contestant.number} {contestant['participation'].contestant.name}"
            score_value = contestant['final_score']
            rank_num = male_final_rankings.index(contestant) + 1
            rank_class = ""
            if rank_num == 1:
                rank_class = "rank-1"
            elif rank_num == 2:
                rank_class = "rank-2"
            elif rank_num == 3:
                rank_class = "rank-3"

            html_content += f"""
                        <tr class="{rank_class}">
                            <td>{rank_num}</td>
                            <td style="text-align: left; padding-left: 8px;">{contestant_name}</td>
                            <td>{score_value:.1f}</td>
                        </tr>
            """

        html_content += """
                        </tbody>
                    </table>
                </div>
                <div class="column female-section">
                    <div class="section-title">FEMALE DIVISION RANKINGS</div>
                    <table class="compact-table">
                        <thead>
                            <tr>
                                <th style="width: 15%;">Rank</th>
                                <th style="width: 55%;">Contestant</th>
                                <th style="width: 30%;">Score</th>
                            </tr>
                        </thead>
                        <tbody>
        """

        for contestant in female_final_rankings:
            contestant_name = f"#{contestant['participation'].contestant.number} {contestant['participation'].contestant.name}"
            score_value = contestant['final_score']
            rank_num = female_final_rankings.index(contestant) + 1
            rank_class = ""
            if rank_num == 1:
                rank_class = "rank-1"
            elif rank_num == 2:
                rank_class = "rank-2"
            elif rank_num == 3:
                rank_class = "rank-3"

            html_content += f"""
                        <tr class="{rank_class}">
                            <td>{rank_num}</td>
                            <td style="text-align: left; padding-left: 8px;">{contestant_name}</td>
                            <td>{score_value:.1f}</td>
                        </tr>
            """

        html_content += """
                        </tbody>
                    </table>
                </div>
            </div>
        </div>
        """
    else:
        # Single column layout if only one division has contestants
        if male_contestants:
            html_content += """
            <div class="section male-section space-efficient">
                <div class="section-title">MALE DIVISION RANKINGS</div>
                <table class="compact-table">
                    <thead>
                        <tr>
                            <th style="width: 15%;">Rank</th>
                            <th style="width: 55%;">Contestant</th>
                            <th style="width: 30%;">Total Score</th>
                        </tr>
                    </thead>
                    <tbody>
            """

            for contestant in male_final_rankings:
                contestant_name = f"#{contestant['participation'].contestant.number} {contestant['participation'].contestant.name}"
                score_value = contestant['final_score']
                rank_num = male_final_rankings.index(contestant) + 1
                rank_class = ""
                if rank_num == 1:
                    rank_class = "rank-1"
                elif rank_num == 2:
                    rank_class = "rank-2"
                elif rank_num == 3:
                    rank_class = "rank-3"

                html_content += f"""
                        <tr class="{rank_class}">
                            <td>{rank_num}</td>
                            <td style="text-align: left; padding-left: 8px;">{contestant_name}</td>
                            <td>{score_value:.1f}</td>
                        </tr>
                """

            html_content += """
                    </tbody>
                </table>
            </div>
            """

        if female_contestants:
            html_content += """
            <div class="section female-section space-efficient">
                <div class="section-title">FEMALE DIVISION RANKINGS</div>
                <table class="compact-table">
                    <thead>
                        <tr>
                            <th style="width: 15%;">Rank</th>
                            <th style="width: 55%;">Contestant</th>
                            <th style="width: 30%;">Total Score</th>
                        </tr>
                    </thead>
                    <tbody>
            """

            for contestant in female_final_rankings:
                contestant_name = f"#{contestant['participation'].contestant.number} {contestant['participation'].contestant.name}"
                score_value = contestant['final_score']
                rank_num = female_final_rankings.index(contestant) + 1
                rank_class = ""
                if rank_num == 1:
                    rank_class = "rank-1"
                elif rank_num == 2:
                    rank_class = "rank-2"
                elif rank_num == 3:
                    rank_class = "rank-3"

                html_content += f"""
                        <tr class="{rank_class}">
                            <td>{rank_num}</td>
                            <td style="text-align: left; padding-left: 8px;">{contestant_name}</td>
                            <td>{score_value:.1f}</td>
                        </tr>
                """

            html_content += """
                    </tbody>
                </table>
            </div>
            """

    # Category Winners Section - only add page break if we have many categories
    if active_round_categories and (male_contestants or female_contestants):
        # Only break page if we have more than 3 categories or many contestants
        needs_page_break = len(active_round_categories) > 3 or (len(male_contestants) + len(female_contestants)) > 20

        if needs_page_break:
            html_content += """
            <div style="page-break-before: always;"></div>
            """

        html_content += """
        <div class="section space-efficient">
            <div style="text-align: center; font-size: 16px; font-weight: bold; margin-bottom: 15px; color: #333; padding: 8px; background-color: #f8f9fa; border-radius: 4px;">
                CATEGORY WINNERS
            </div>
        </div>
        """

        # Category Winners Section
        for rc in active_round_categories:
            category_name = rc.category.name

            # Get male winner for this category
            male_scores = []
            for participation in male_contestants:
                contestant_scores = Score.query.filter_by(
                    contestant_id=participation.contestant_id,
                    round_category_id=rc.id,
                    is_submitted=True
                ).all()

                if contestant_scores:
                    if scoring_method == 'average_rank':
                        total_rank = 0
                        judge_count = 0
                        for judge in all_judges:
                            judge_scores = Score.query.filter_by(
                                judge_id=judge.id,
                                round_category_id=rc.id,
                                is_submitted=True
                            ).order_by(Score.raw_score.desc()).all()
                            for rank, score in enumerate(judge_scores, 1):
                                if score.contestant_id == participation.contestant_id:
                                    total_rank += rank
                                    judge_count += 1
                                    break
                        avg_score = (total_rank / judge_count) if judge_count > 0 else 999

                    elif scoring_method == 'total_score':
                        avg_score = sum(s.raw_score for s in contestant_scores)
                    else: # average_score (default)
                        avg_score = sum(s.raw_score for s in contestant_scores) / len(contestant_scores)

                    male_scores.append({
                        'participation': participation,
                        'score': avg_score
                    })

            # Get female winner for this category
            female_scores = []
            for participation in female_contestants:
                contestant_scores = Score.query.filter_by(
                    contestant_id=participation.contestant_id,
                    round_category_id=rc.id,
                    is_submitted=True
                ).all()

                if contestant_scores:
                    if scoring_method == 'average_rank':
                        total_rank = 0
                        judge_count = 0
                        for judge in all_judges:
                            judge_scores = Score.query.filter_by(
                                judge_id=judge.id,
                                round_category_id=rc.id,
                                is_submitted=True
                            ).order_by(Score.raw_score.desc()).all()
                            for rank, score in enumerate(judge_scores, 1):
                                if score.contestant_id == participation.contestant_id:
                                    total_rank += rank
                                    judge_count += 1
                                    break
                        avg_score = (total_rank / judge_count) if judge_count > 0 else 999

                    elif scoring_method == 'total_score':
                        avg_score = sum(s.raw_score for s in contestant_scores)
                    else: # average_score (default)
                        avg_score = sum(s.raw_score for s in contestant_scores) / len(contestant_scores)

                    female_scores.append({
                        'participation': participation,
                        'score': avg_score
                    })


            # Sort and get winners
            male_winner = None
            female_winner = None

            if male_scores:
                male_scores.sort(key=lambda x: x['score'], reverse=True)
                male_winner = male_scores[0]

            if female_scores:
                female_scores.sort(key=lambda x: x['score'], reverse=True)
                female_winner = female_scores[0]

            # Add category winner section to HTML
            if male_winner or female_winner:
                html_content += f"""
                <div class="section avoid-break" style="margin-bottom: 18px;">
                    <div style="background-color: #fff3cd; padding: 6px; margin-bottom: 8px; border-radius: 3px; text-align: center; border: 1px solid #ffc107;">
                        <h6 style="color: #856404; font-size: 12px; font-weight: bold; margin: 0;">{category_name.upper()} CATEGORY WINNERS</h6>
                    </div>
                    <table class="compact-table">
                        <thead>
                            <tr>
                                <th style="background-color: #ffc107; color: #000; width: 30%;">Division</th>
                                <th style="background-color: #ffc107; color: #000; width: 50%;">Contestant</th>
                                <th style="background-color: #ffc107; color: #000; width: 20%;">Score</th>
                            </tr>
                        </thead>
                        <tbody>
                """

                if male_winner:
                    contestant_name = f"#{male_winner['participation'].contestant.number} {male_winner['participation'].contestant.name}"
                    division_name = male_winner['participation'].contestant.division.name
                    html_content += f"""
                        <tr style="background-color: #e3f2fd;">
                            <td style="color: #1565c0; font-weight: bold;">MALE ({division_name})</td>
                            <td style="text-align: left; padding-left: 8px; color: #000;">{contestant_name}</td>
                            <td style="font-weight: bold; color: #000;">{male_winner['score']:.1f}</td>
                        </tr>
                    """

                if female_winner:
                    contestant_name = f"#{female_winner['participation'].contestant.number} {female_winner['participation'].contestant.name}"
                    division_name = female_winner['participation'].contestant.division.name
                    html_content += f"""
                        <tr style="background-color: #fce4ec;">
                            <td style="color: #c2185b; font-weight: bold;">FEMALE ({division_name})</td>
                            <td style="text-align: left; padding-left: 8px; color: #000;">{contestant_name}</td>
                            <td style="font-weight: bold; color: #000;">{female_winner['score']:.1f}</td>
                        </tr>
                    """

                html_content += """
                        </tbody>
                    </table>
                </div>
                """

        # Smart page break - only if we have many categories or previous content is heavy
        total_categories = len(active_round_categories)
        total_contestants = len(male_contestants) + len(female_contestants)

        # Only break page if we have many categories or many contestants
        if total_categories > 2 or total_contestants > 15:
            html_content += """
            <div style="page-break-before: always;"></div>
            """

        html_content += """
        <div class="section space-efficient">
            <div style="text-align: center; font-size: 16px; margin-bottom: 15px; color: #333; font-weight: bold; padding: 8px; background-color: #f8f9fa; border-radius: 4px;">
                CATEGORY RANKINGS BY DIVISION
            </div>
        </div>
        """

        # Calculate Category Rankings Per Division
        for rc in active_round_categories:
            category_name = rc.category.name

            # Group contestants by division for this category
            male_category_scores = []
            female_category_scores = []

            # Calculate male scores for this category
            for participation in male_contestants:
                contestant_scores = Score.query.filter_by(
                    contestant_id=participation.contestant_id,
                    round_category_id=rc.id,
                    is_submitted=True
                ).all()

                if contestant_scores:
                    if scoring_method == 'average_rank':
                        total_rank = 0
                        judge_count = 0
                        for judge in all_judges:
                            judge_scores = Score.query.filter_by(
                                judge_id=judge.id,
                                round_category_id=rc.id,
                                is_submitted=True
                            ).order_by(Score.raw_score.desc()).all()
                            for rank, score in enumerate(judge_scores, 1):
                                if score.contestant_id == participation.contestant_id:
                                    total_rank += rank
                                    judge_count += 1
                                    break
                        avg_score = (total_rank / judge_count) if judge_count > 0 else 999

                    elif scoring_method == 'total_score':
                        avg_score = sum(s.raw_score for s in contestant_scores)
                    else: # average_score (default)
                        avg_score = sum(s.raw_score for s in contestant_scores) / len(contestant_scores)

                    male_category_scores.append({
                        'participation': participation,
                        'score': avg_score
                    })

            # Calculate female scores for this category
            for participation in female_contestants:
                contestant_scores = Score.query.filter_by(
                    contestant_id=participation.contestant_id,
                    round_category_id=rc.id,
                    is_submitted=True
                ).all()

                if contestant_scores:
                    if scoring_method == 'average_rank':
                        total_rank = 0
                        judge_count = 0
                        for judge in all_judges:
                            judge_scores = Score.query.filter_by(
                                judge_id=judge.id,
                                round_category_id=rc.id,
                                is_submitted=True
                            ).order_by(Score.raw_score.desc()).all()
                            for rank, score in enumerate(judge_scores, 1):
                                if score.contestant_id == participation.contestant_id:
                                    total_rank += rank
                                    judge_count += 1
                                    break
                        avg_score = (total_rank / judge_count) if judge_count > 0 else 999

                    elif scoring_method == 'total_score':
                        avg_score = sum(s.raw_score for s in contestant_scores)
                    else: # average_score (default)
                        avg_score = sum(s.raw_score for s in contestant_scores) / len(contestant_scores)

                    female_category_scores.append({
                        'participation': participation,
                        'score': avg_score
                    })

            # Sort and rank within each division
            male_category_scores.sort(key=lambda x: x['score'], reverse=True)
            female_category_scores.sort(key=lambda x: x['score'], reverse=True)

            # Assign ranks
            for idx, score_data in enumerate(male_category_scores):
                score_data['category_rank'] = idx + 1
            for idx, score_data in enumerate(female_category_scores):
                score_data['category_rank'] = idx + 1


            # Add to HTML if we have scores for either division
            if male_category_scores or female_category_scores:
                html_content += f"""
                <div class="section avoid-break" style="margin-bottom: 20px;">
                    <div style="color: #000; font-size: 14px; font-weight: bold; margin-bottom: 12px; text-align: center; background-color: #e9ecef; padding: 8px; border-radius: 4px; border: 1px solid #dee2e6;">
                        {category_name.upper()} CATEGORY RANKINGS
                    </div>
                    <div class="two-column">
                """

                # Male rankings column
                if male_category_scores:
                    html_content += f"""
                    <div class="column male-section">
                        <div style="background-color: #e3f2fd; padding: 6px; margin-bottom: 8px; border-radius: 3px; border: 1px solid #1976d2;">
                            <h6 style="color: #1565c0; font-size: 12px; font-weight: bold; margin: 0; text-align: center;">MALE DIVISION</h6>
                        </div>
                        <table class="compact-table">
                            <thead>
                                <tr>
                                    <th style="width: 15%;">Rank</th>
                                    <th style="width: 60%;">Contestant</th>
                                    <th style="width: 25%;">Score</th>
                                </tr>
                            </thead>
                            <tbody>
                    """

                    for score_data in male_category_scores:
                        contestant_name = f"#{score_data['participation'].contestant.number} {score_data['participation'].contestant.name}"
                        rank_class = ""
                        if score_data['category_rank'] == 1:
                            rank_class = "rank-1"
                        elif score_data['category_rank'] == 2:
                            rank_class = "rank-2"
                        elif score_data['category_rank'] == 3:
                            rank_class = "rank-3"

                        html_content += f"""
                            <tr class="{rank_class}">
                                <td>{score_data['category_rank']}</td>
                                <td style="text-align: left; padding-left: 6px;">{contestant_name}</td>
                                <td>{score_data['score']:.1f}</td>
                            </tr>
                        """

                    html_content += """
                            </tbody>
                        </table>
                    </div>
                    """
                else:
                    html_content += """
                    <div class="column male-section">
                        <div style="background-color: #e3f2fd; padding: 6px; margin-bottom: 8px; border-radius: 3px; border: 1px solid #1976d2;">
                            <h6 style="color: #1565c0; font-size: 12px; font-weight: bold; margin: 0; text-align: center;">MALE DIVISION</h6>
                        </div>
                        <div style="padding: 15px; text-align: center; color: #666; font-style: italic; font-size: 10px;">No scores available</div>
                    </div>
                    """

                # Female rankings column
                if female_category_scores:
                    html_content += f"""
                    <div class="column female-section">
                        <div style="background-color: #fce4ec; padding: 6px; margin-bottom: 8px; border-radius: 3px; border: 1px solid #e91e63;">
                            <h6 style="color: #c2185b; font-size: 12px; font-weight: bold; margin: 0; text-align: center;">FEMALE DIVISION</h6>
                        </div>
                        <table class="compact-table">
                            <thead>
                                <tr>
                                    <th style="width: 15%;">Rank</th>
                                    <th style="width: 60%;">Contestant</th>
                                    <th style="width: 25%;">Score</th>
                                </tr>
                            </thead>
                            <tbody>
                    """

                    for score_data in female_category_scores:
                        contestant_name = f"#{score_data['participation'].contestant.number} {score_data['participation'].contestant.name}"
                        rank_class = ""
                        if score_data['category_rank'] == 1:
                            rank_class = "rank-1"
                        elif score_data['category_rank'] == 2:
                            rank_class = "rank-2"
                        elif score_data['category_rank'] == 3:
                            rank_class = "rank-3"

                        html_content += f"""
                            <tr class="{rank_class}">
                                <td>{score_data['category_rank']}</td>
                                <td style="text-align: left; padding-left: 6px;">{contestant_name}</td>
                                <td>{score_data['score']:.1f}</td>
                            </tr>
                        """

                    html_content += """
                            </tbody>
                        </table>
                    </div>
                    """
                else:
                    html_content += """
                    <div class="column female-section">
                        <div style="background-color: #fce4ec; padding: 6px; margin-bottom: 8px; border-radius: 3px; border: 1px solid #e91e63;">
                            <h6 style="color: #c2185b; font-size: 12px; font-weight: bold; margin: 0; text-align: center;">FEMALE DIVISION</h6>
                        </div>
                        <div style="padding: 15px; text-align: center; color: #666; font-style: italic; font-size: 10px;">No scores available</div>
                    </div>
                    """

                html_content += """
                    </div>
                </div>
                """



    # Judge Signatures Section
    html_content += """
        <div class="signatures">
            <div class="section-title">Judge Signatures</div>
            <br><br>
            <div class="signature-label">
                Judge Name: <span class="signature-line"></span> &nbsp;&nbsp;&nbsp; Signature: <span class="signature-line"></span>
            </div>
            <div class="signature-label">
                Judge Name: <span class="signature-line"></span> &nbsp;&nbsp;&nbsp; Signature: <span class="signature-line"></span>
            </div>
            <div class="signature-label">
                Judge Name: <span class="signature-line"></span> &nbsp;&nbsp;&nbsp; Signature: <span class="signature-line"></span>
            </div>
            <div class="signature-label">
                Judge Name: <span class="signature-line"></span> &nbsp;&nbsp;&nbsp; Signature: <span class="signature-line"></span>
            </div>
            <div class="signature-label">
                Judge Name: <span class="signature-line"></span> &nbsp;&nbsp;&nbsp; Signature: <span class="signature-line"></span>
            </div>
        </div>
    </body>
    </html>
    """

    # Generate PDF
    try:
        font_config = FontConfiguration()
        html = HTML(string=html_content)
        css = CSS(string="""
            @page { 
                size: A4; 
                margin: 15mm;
            }
        """, font_config=font_config)

        pdf = html.write_pdf(stylesheets=[css], font_config=font_config)
        return pdf
    except Exception as e:
        # Fallback to CSV if PDF generation fails
        print(f"PDF generation failed: {e}")
        return export_to_csv(round_id, division_id).encode('utf-8')